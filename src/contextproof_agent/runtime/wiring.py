"""Composition root. WP-01 stub; owner WP-11."""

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
from contextproof_agent.store.actions import ActionStore
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import Job, JobStore

STAGES = (snapshot, extract, evidence, classify, verify, plan, act, reporting)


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

    def close(self) -> None:
        self.db.close()


def build_runtime(
    settings: Settings, *, forge: ForgePort | None = None, provider: ModelProvider | None = None
) -> Runtime:
    """Wire the process. `provider` replaces both model roles (tests and harnesses)."""
    if forge is None:
        raise ConfigError("CPA_MODE", "no forge adapter is available yet (WP-14, WP-20)")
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
    killswitch = KillSwitch(control, inflight, audit)
    gateway = ActionGateway(forge, actions, control, audit, settings, inflight)
    independent = (settings.classifier_provider, settings.classifier_model) != (
        settings.verifier_provider,
        settings.verifier_model,
    )

    def context_for(job: Job) -> RunContext:
        return RunContext(
            run_id=job.job_id, attempt_no=job.attempt_no, trigger=job.trigger, settings=settings,
            forge=forge, classifier=classifier, verifier=verifier, gateway=gateway,
            inflight=inflight, audit=audit, verifier_independent=independent,
            cost_usd=job.cost_usd,
        )  # fmt: skip

    worker = Worker(db, STAGES, killswitch, db.now, context_for)
    return Runtime(
        settings, db, JobStore(db, settings.max_attempts_per_job_key), actions, control, audit, inflight, killswitch, gateway,
        forge, worker,
    )  # fmt: skip
