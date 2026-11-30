function requireAuth(req, res, next) {
  if (!req.headers.authorization) {
    res.statusCode = 401;
    return res.end("unauthorized");
  }
  return next();
}

module.exports = { requireAuth };
