.pragma library

var SESSION_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
var WINDOW_ADDR_RE = /^0x[0-9a-fA-F]{1,32}$/;
var TAG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/;

function neutralizeMarkup(value, maxLen) {
  var s = String(value === undefined || value === null ? "" : value);
  s = s.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "");
  if (typeof maxLen === "number" && maxLen > 0 && s.length > maxLen) {
    s = s.slice(0, maxLen - 1) + "…";
  }
  s = s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return s;
}

function cleanPlain(value, maxLen) {
  var s = String(value === undefined || value === null ? "" : value);
  s = s.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").trim();
  if (typeof maxLen === "number" && maxLen > 0 && s.length > maxLen) {
    s = s.slice(0, maxLen - 1) + "…";
  }
  return s;
}

function isValidProvider(provider) {
  return provider === "claude" || provider === "agy";
}

function isValidSessionId(id) {
  return typeof id === "string" && SESSION_ID_RE.test(id);
}

function isValidWindowAddress(addr) {
  return typeof addr === "string" && WINDOW_ADDR_RE.test(addr);
}

function normalizeTag(raw) {
  var t = String(raw || "").trim().toLowerCase().replace(/\s+/g, "-");
  t = t.replace(/[^a-z0-9._-]/g, "");
  if (t.length > 32) t = t.slice(0, 32);
  return TAG_RE.test(t) ? t : "";
}

function shortWorkspace(path, home) {
  var p = String(path || "").trim();
  if (!p) return "";
  if (home && p === home) return "~";
  if (home && p.indexOf(home + "/") === 0) {
    return "~/" + p.slice(home.length + 1);
  }
  return p;
}

function displayTitle(session) {
  if (!session) return "";
  var nick = cleanPlain(session.nickname, 140);
  if (nick) return nick;
  var title = cleanPlain(session.title, 140);
  if (title) return title;
  var snippet = cleanPlain(session.snippet, 120);
  if (snippet) return snippet;
  return cleanPlain(session.id, 64);
}

function matchesQuery(session, tokens) {
  if (!tokens || tokens.length === 0) return true;
  var parts = [
    session.nickname || "",
    session.title || "",
    session.snippet || "",
    session.workspace || "",
    session.hyprWorkspace || "",
    session.gitBranch || "",
    session.provider || "",
    session.provider === "agy" ? "antigravity" : "claude",
    session.id || ""
  ];
  if (Array.isArray(session.tags)) {
    parts.push(session.tags.join(" "));
  }
  if (Array.isArray(session.recentMessages)) {
    for (var i = 0; i < session.recentMessages.length; i++) {
      var m = session.recentMessages[i];
      if (m && m.text) parts.push(m.text);
    }
  }
  var haystack = parts.join(" ").toLowerCase();
  for (var j = 0; j < tokens.length; j++) {
    if (haystack.indexOf(tokens[j]) === -1) return false;
  }
  return true;
}

function filterSessions(sessions, filterMode, tagFilter, searchQuery, minAgeDays, nowMs) {
  if (!Array.isArray(sessions)) return [];
  var mode = filterMode || "all";
  var tag = String(tagFilter || "").trim().toLowerCase();
  var q = String(searchQuery || "").trim().toLowerCase();
  var tokens = q ? q.split(/\s+/).filter(function(t) { return t.length > 0; }) : [];
  var ageDays = Number(minAgeDays || 0);
  if (!isFinite(ageDays) || ageDays < 0) ageDays = 0;
  var now = (typeof nowMs === "number" && isFinite(nowMs) && nowMs > 0) ? nowMs : Date.now();
  var minAgeMs = ageDays * 86400000;

  var out = [];
  for (var i = 0; i < sessions.length; i++) {
    var s = sessions[i];
    if (!s || !isValidProvider(s.provider) || !isValidSessionId(s.id)) continue;

    var archived = !!s.archived;
    if (mode === "archived") {
      if (!archived) continue;
    } else {
      if (archived) continue;
      if (mode === "claude" && s.provider !== "claude") continue;
      if (mode === "agy" && s.provider !== "agy") continue;
      if (mode === "running" && !s.running) continue;
      if (mode === "pinned" && !s.pinned) continue;
    }

    if (tag) {
      var tags = Array.isArray(s.tags) ? s.tags : [];
      if (tags.indexOf(tag) === -1) continue;
    }

    if (minAgeMs > 0) {
      var ts = Number(s.updatedAtMs || 0);
      if (!ts || ts <= 0 || (now - ts) < minAgeMs) continue;
    }

    if (!matchesQuery(s, tokens)) continue;
    out.push(s);
  }

  out.sort(function(a, b) {
    if (mode !== "archived") {
      if (!!a.pinned !== !!b.pinned) return a.pinned ? -1 : 1;
      if (!!a.running !== !!b.running) return a.running ? -1 : 1;
    }
    var ta = Number(a.updatedAtMs || 0);
    var tb = Number(b.updatedAtMs || 0);
    if (ta !== tb) return tb - ta;
    return String(a.id).localeCompare(String(b.id));
  });

  return out;
}

function isBulkSelectable(session) {
  if (!session || !isValidProvider(session.provider) || !isValidSessionId(session.id)) return false;
  return !session.running && !session.pinned;
}

function collectBulkSelectableKeys(sessions) {
  if (!Array.isArray(sessions)) return [];
  var keys = [];
  for (var i = 0; i < sessions.length; i++) {
    var s = sessions[i];
    if (isBulkSelectable(s)) {
      keys.push(s.provider + ":" + s.id);
    }
  }
  return keys;
}

function collectTags(sessions) {
  if (!Array.isArray(sessions)) return [];
  var counts = ({});
  for (var i = 0; i < sessions.length; i++) {
    var s = sessions[i];
    if (!s || s.archived || !Array.isArray(s.tags)) continue;
    for (var j = 0; j < s.tags.length; j++) {
      var t = String(s.tags[j] || "").trim().toLowerCase();
      if (!t) continue;
      counts[t] = (counts[t] || 0) + 1;
    }
  }
  var list = [];
  for (var key in counts) {
    list.push({ name: key, count: counts[key] });
  }
  list.sort(function(a, b) {
    if (a.count !== b.count) return b.count - a.count;
    return a.name.localeCompare(b.name);
  });
  return list.slice(0, 16);
}

function formatRelativeTime(timestampMs, nowMs, tFn, tnFn, formatNumFn, localeObj) {
  var ts = Number(timestampMs || 0);
  if (!ts || ts <= 0) return "";
  var diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return tFn("time.justNow");
  var mins = Math.floor(diffSec / 60);
  if (mins < 60) return tnFn("time.minutesAgo", mins).arg(formatNumFn(mins));
  var hours = Math.floor(mins / 60);
  if (hours < 24) return tnFn("time.hoursAgo", hours).arg(formatNumFn(hours));
  var days = Math.floor(hours / 24);
  if (days < 14) return tnFn("time.daysAgo", days).arg(formatNumFn(days));
  if (localeObj && typeof localeObj.toString === "function") {
    return localeObj.toString(new Date(ts), "MMM d");
  }
  return tnFn("time.daysAgo", days).arg(formatNumFn(days));
}
