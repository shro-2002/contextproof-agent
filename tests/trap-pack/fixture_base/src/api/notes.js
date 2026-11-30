const { requireAuth } = require("../middleware/auth.js");

function listNotes(req, res) {
  requireAuth(req, res, () => res.end(JSON.stringify([])));
}

module.exports = { listNotes };
