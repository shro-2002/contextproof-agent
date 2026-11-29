"""Composition root (LLD section 1): the only place that builds the process's parts."""

import asyncio
import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from contextproof_agent.actions.gateway import ActionGateway
from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.control.killswitch import (
    KillSwitch,
    close_admission_at_startup,
    kill_state_reader,
)
from contextproof_agent.control.watcher import ControlWatcher
from contextproof_agent.domain.errors import ConfigError
from contextproof_agent.forge.base import ForgePort
from contextproof_agent.model.ledger import prepare_ledger
from contextproof_agent.model.provider import ModelProvider
from contextproof_agent.model.registry import MeteredProvider, get_provider
from contextproof_agent.pipeline import (
    act,
    classify,
    evidence,
    extract,
    plan,
    reporting,
    snapshot,
    verify,
)
from contextproof_agent.runtime.stages import RunContext
from contextproof_agent.runtime.worker import Worker
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import Job, JobStore

STAGES = (snapshot, extract, evidence, classify, verify, plan, act, reporting)
FACTORY_MODULE = "contextproof_agent.forge.factory"  # WP-14
TRACE_MODULE = "contextproof_agent.audit.trace"  # WP-08


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    db: Database
    jobs: JobStore
    actions: ActionStore
    control: ControlStore
    audit: AuditLog
    inflight: InFlightRegistry
    killswitch: KillSwitch
    gateway: ActionGateway
    forge: ForgePort
    worker: Worker
    watcher: ControlWatcher
    egress: EgressClient | None = None  # only when this module built the forge

    def close(self) -> None:
        self.db.close()

    async def aclose(self) -> None:
        if self.egress:
            await self.egress.aclose()
        self.close()


def _optional_module(name: str):
    """A module another work package delivers, or None while it does not exist."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as err:
        if err.name != name:
            raise  # one of its dependencies is missing; do not disguise it
        return None


def _forge_factory() -> Callable[..., ForgePort]:
    if module := _optional_module(FACTORY_MODULE):
        return module.make_forge
    raise ConfigError("CPA_MODE", "no forge adapter is available yet (WP-14, WP-20)")


def _is_verifier_independent(settings: Settings) -> bool:
    classifier = (settings.classifier_provider, settings.classifier_model)
    return classifier != (settings.verifier_provider, settings.verifier_model)


def _build_forge(
    make_forge: Callable[..., ForgePort], settings: Settings, **deps: object
) -> tuple[ForgePort, EgressClient]:
    # No `loopback_port`: forge and SDK clients never reach the local server.
    hosts = DEFAULT_ALLOWED_HOSTS | frozenset(settings.egress_extra_hosts)
    egress = EgressClient(hosts, audit=deps["audit"])
    return make_forge(settings, egress=egress, **deps), egress


def _trace_export(db: Database, settings: Settings) -> Callable[[str], Awaitable[object]] | None:
    if module := _optional_module(TRACE_MODULE):
        export = module.export_trace
        return lambda run_id: asyncio.to_thread(export, db, run_id, settings.trace_dir)
    return None


def build_runtime(
    settings: Settings, *, forge: ForgePort | None = None, provider: ModelProvider | None = None
) -> Runtime:
    """Wire the process. `provider` replaces both model roles (tests and harnesses)."""
    make_forge = None if forge else _forge_factory()
    classifier = provider or get_provider("classify", settings)[0]
    verifier = provider or get_provider("verify", settings)[0]
    db = Database(settings.db_path)
    db.migrate()
    audit = AuditLog(db, settings.secret_values())
    prepare_ledger(db, audit, settings)
    classifier = MeteredProvider(classifier, db, audit, settings)
    verifier = MeteredProvider(verifier, db, audit, settings)
    actions, control = ActionStore(db), ControlStore(db)
    inflight = InFlightRegistry(kill_state_reader(control))
    close_admission_at_startup(control, inflight)
    egress = None
    if make_forge:  # after the registry: LocalForge runs git under the kill switch
        forge, egress = _build_forge(make_forge, settings, audit=audit, db=db, inflight=inflight)
    killswitch = KillSwitch(control, inflight, audit)
    gateway = ActionGateway(forge, actions, control, audit, settings, inflight)
    independent = _is_verifier_independent(settings)

    def context_for(job: Job) -> RunContext:
        return RunContext(
            run_id=job.job_id, attempt_no=job.attempt_no, trigger=job.trigger, settings=settings,
            forge=forge, classifier=classifier, verifier=verifier, gateway=gateway,
            inflight=inflight, audit=audit, verifier_independent=independent,
            cost_usd=job.cost_usd,
        )  # fmt: skip

    worker = Worker(
        db, STAGES, killswitch, lambda: db.now(), context_for,
        export=_trace_export(db, settings),
    )  # fmt: skip
    jobs = JobStore(db, settings.max_attempts_per_job_key)
    watcher = ControlWatcher(control, inflight)
    return Runtime(
        settings, db, jobs, actions, control, audit, inflight, killswitch, gateway, forge,
        worker, watcher, egress,
    )  # fmt: skip
