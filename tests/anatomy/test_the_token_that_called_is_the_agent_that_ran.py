"""Every agent on the ops plane presents its OWN Wing principal, and that
principal is narrower than the operator's.

THE DEFECT. `roles/pazny.wing/tasks/post.yml` has provisioned a named
`api_tokens` row per agent since A8 — conductor, librarian, surveyor,
upgrade-architect — and `BaseApiPresenter::getActorId()` writes that row's
`name` onto every write as `actor_id`. The apparatus for per-agent attribution
was complete. It was also unreached from the CLI path: `tools/run-agent.sh`
exports the RUNNING Wing job's whole environment (deliberately — see its
header), which includes the operator's `WING_API_TOKEN`, and `McpWingTool`
read exactly that variable. So a supervised run signed the operator's name to
the agent's work, and `events.actor_id` said `ansible-provisioned` for every
one of them. Nothing was broken; nothing was attributable either.

WHAT THIS FILE PINS, in the order the request travels:

1. `TokenRepository::permits()` — the decision, exercised for real in PHP over
   the whole matrix, including the two directions that matter: a read-scoped
   token REFUSED on a write, and an unscoped token refused on both. Every
   mint now names its scopes (provision-token.php refuses one without), so an
   unscoped row is one nobody declared (NULL-deny, operator ruling 2026-12-11).

2. `BaseApiPresenter::startup()` — that the decision is actually consulted,
   and that its refusal is 403 and not 401. A 401 tells a correctly
   authenticated caller to re-authenticate, which it cannot fix.

3. `api_tokens.scopes` reaches a PRE-EXISTING database. Built by running the
   real `bin/init-db.php` against a legacy-shaped table, because a column
   declared only in the CREATE is a column no live wing.db ever gets —
   `CREATE TABLE IF NOT EXISTS` is a no-op there, which is the exact failure
   the file's own row_hash comment records.

4. The reader: for every agent session, the events it owns must carry the
   agent's own name. Run against the FIXED fixture and against the broken one
   — a reader that cannot see the defect it was written for is not a reader.

6. THE OTHER HALF OF THE PRINCIPAL (added 2026-08-28). A scoped Wing token on
   a runtime that never authenticates to Bone is half a principal. Measured on
   the first bound night (`docs/plans/rsi-research/07-first-bound-night.md`
   §4): the CLI runner exchanges the agent's client_credentials and hands the
   child `NOS_AUTHENTIK_TOKEN`; the BOUND path performed no exchange at all,
   `McpBoneTool` sent no `Authorization` header, and every Bone endpoint
   behind `require_scope()` answered 401. Pinned by running the mint against a
   stub token endpoint (the token, and the scopes Authentik only grants when
   asked) and by driving the real `McpBoneTool` over a mocked transport —
   with the tokenless case run too, because that is the state that shipped.
"""

from __future__ import annotations

import http.server
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WING = REPO / "files/anatomy/wing"
TOKEN_REPO = WING / "app/Model/TokenRepository.php"
BASE_PRESENTER = WING / "app/Presenters/Api/BaseApiPresenter.php"
INIT_DB = WING / "bin/init-db.php"

php_only = pytest.mark.skipif(
    shutil.which("php") is None, reason="php not installed on this runner"
)


def code_only(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"^\s*//.*$", "", src, flags=re.M)


# ── 1. the decision ──────────────────────────────────────────────────────────

# (scopes, method, expected). `None`/'' is an unscoped row: it grants nothing (ruling 2026-12-11 #0).
MATRIX = [
    (None, "GET", False),
    (None, "POST", False),
    ("", "POST", False),
    ("wing.read", "GET", True),
    ("wing.read", "HEAD", True),
    ("wing.read", "POST", False),
    ("wing.read", "DELETE", False),
    ("wing.read", "PUT", False),
    ("wing.read,wing.write", "POST", True),
    ("wing.write", "GET", True),
    ("wing.write", "POST", True),
    (" wing.read , wing.write ", "POST", True),
    ("cortex.get", "GET", False),
    ("cortex.get", "POST", False),
]


@php_only
def test_a_read_scoped_token_is_refused_on_a_write():
    """Loads the class and calls it. A grep would pass against a body that
    returns true unconditionally, which is precisely the shape a hurried
    'unblock the converge' edit produces."""
    script = (
        f"require '{TOKEN_REPO}';\n"
        "$out = [];\n"
        "foreach (json_decode(file_get_contents('php://stdin'), true) as $c) {\n"
        "  $out[] = App\\Model\\TokenRepository::permits($c[0], $c[1]);\n"
        "}\n"
        "echo json_encode($out);\n"
    )
    proc = subprocess.run(
        ["php", "-r", script],
        input=json.dumps([[s, m] for s, m, _ in MATRIX]),
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, f"php refused to load TokenRepository:\n{proc.stderr}"
    got = json.loads(proc.stdout)
    wrong = [
        f"scopes={s!r} {m} -> {g} (want {w})"
        for (s, m, w), g in zip(MATRIX, got) if g != w
    ]
    assert not wrong, (
        "TokenRepository::permits() decides the ops plane's route class "
        "wrongly:\n  " + "\n  ".join(wrong)
        + "\n\nA read-scoped token that passes a write is the whole point of "
        "the column; an unscoped one that passes anything is a grant nobody "
        "declared."
    )


# ── 2. the enforcement site ──────────────────────────────────────────────────

def _startup_body() -> str:
    code = code_only(BASE_PRESENTER.read_text(encoding="utf-8"))
    m = re.search(
        r"public function startup\(\)\s*:\s*void\s*\{(.*?)\n\t\}", code, re.S
    )
    assert m, "BaseApiPresenter::startup() body not parseable"
    return m.group(1)


def test_the_scope_check_runs_on_every_authenticated_request():
    body = _startup_body()
    assert re.search(r"TokenRepository::permits\s*\(", body), (
        "BaseApiPresenter::startup() no longer consults "
        "TokenRepository::permits(). The column then records an intent "
        "nothing enforces — a scope that is documented and unchecked is "
        "worse than none, because it reads as protection."
    )
    assert "scopes" in body, (
        "startup() calls permits() without passing the validated token's "
        "`scopes` — the check is running against something else."
    )
    # Ordering: the scope check is meaningless before the token is validated.
    assert body.index("requireTokenAuth") < body.index("TokenRepository::permits"), (
        "the scope check runs BEFORE requireTokenAuth() — it would read "
        "$validatedToken while it is still null, i.e. it decides nothing "
        "about the caller."
    )


def test_the_refusal_is_403_and_not_401():
    body = _startup_body()
    m = re.search(r"permits\s*\(.*?\)\s*\)\s*\{(.*?)\n\t\t\}", body, re.S)
    assert m, "the permits() refusal branch is not parseable"
    branch = m.group(1)
    assert "403" in branch or "S403_Forbidden" in branch, (
        "a scope refusal answers with something other than 403. The caller "
        "authenticated correctly and is not permitted; 401 tells it to "
        "retry the one thing that already worked."
    )


# ── 3. the column reaches a pre-existing database ────────────────────────────

LEGACY_API_TOKENS = """
CREATE TABLE api_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token       TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL DEFAULT 'default',
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_used_at TEXT,
    active      INTEGER NOT NULL DEFAULT 1
);
"""


def _columns(db: Path, table: str) -> set[str]:
    con = sqlite3.connect(db)
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


@php_only
def test_the_scopes_column_reaches_an_existing_database(tmp_path):
    """The estate's wing.db already exists. A column added only to the CREATE
    would never appear there, and every scoped provision would fail on
    `no such column: scopes` — after the converge had already reported the
    token written."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    con = sqlite3.connect(data_dir / "wing.db")
    con.executescript(LEGACY_API_TOKENS)
    con.commit()
    con.close()

    proc = subprocess.run(
        ["php", str(INIT_DB), f"--data-dir={data_dir}"],
        capture_output=True, text=True, timeout=180, cwd=str(WING),
    )
    assert proc.returncode == 0, f"init-db.php failed:\n{proc.stdout}\n{proc.stderr}"
    cols = _columns(data_dir / "wing.db", "api_tokens")
    assert "scopes" in cols, (
        "bin/init-db.php's ALTER sweep does not add api_tokens.scopes to a "
        f"pre-existing database (columns: {sorted(cols)}). CREATE TABLE IF "
        "NOT EXISTS is a no-op on every live wing.db."
    )


# ── 4. the reader ────────────────────────────────────────────────────────────

FIXTURE = """
CREATE TABLE api_tokens (id INTEGER PRIMARY KEY, name TEXT, scopes TEXT);
CREATE TABLE agent_sessions (uuid TEXT PRIMARY KEY, agent_name TEXT);
CREATE TABLE events (id INTEGER PRIMARY KEY, type TEXT, actor_id TEXT,
                     actor_action_id TEXT);
INSERT INTO api_tokens (name, scopes) VALUES
    ('ansible-provisioned', NULL),
    ('surveyor', 'wing.read'),
    ('librarian', 'wing.read,wing.write');
INSERT INTO agent_sessions VALUES
    ('11111111-1111-1111-1111-111111111111', 'surveyor'),
    ('22222222-2222-2222-2222-222222222222', 'librarian');
"""

FIXED = """
INSERT INTO events (type, actor_id, actor_action_id) VALUES
    ('agent_tool_use', 'surveyor',  '11111111-1111-1111-1111-111111111111'),
    ('agent_message',  'surveyor',  '11111111-1111-1111-1111-111111111111'),
    ('agent_tool_use', 'librarian', '22222222-2222-2222-2222-222222222222');
"""

# What the estate actually recorded: every agent borrowing the operator's
# bearer out of the daemon environment.
BROKEN = """
INSERT INTO events (type, actor_id, actor_action_id) VALUES
    ('agent_tool_use', 'ansible-provisioned', '11111111-1111-1111-1111-111111111111'),
    ('agent_message',  'ansible-provisioned', '11111111-1111-1111-1111-111111111111'),
    ('agent_tool_use', 'ansible-provisioned', '22222222-2222-2222-2222-222222222222');
"""


def misattributed(db: Path) -> list[tuple[str, str, str]]:
    """(session_uuid, agent that ran, token name that got recorded) for every
    event whose recorded principal is not the owning session's agent.

    Reads the store, decides nothing about what it finds — an event owned by
    no session is not this reader's business, so the join is inner.
    """
    con = sqlite3.connect(db)
    try:
        return con.execute(
            """
            SELECT s.uuid, s.agent_name, e.actor_id
              FROM events e
              JOIN agent_sessions s ON s.uuid = e.actor_action_id
             WHERE e.actor_id IS NOT s.agent_name
             ORDER BY e.id
            """
        ).fetchall()
    finally:
        con.close()


def _fixture(tmp_path: Path, events_sql: str, name: str) -> Path:
    db = tmp_path / name
    con = sqlite3.connect(db)
    con.executescript(FIXTURE + events_sql)
    con.commit()
    con.close()
    return db


def test_the_reader_sees_the_shared_token(tmp_path):
    """Run against the BROKEN state first. A reader only checked against the
    fixed one passes by being blind."""
    found = misattributed(_fixture(tmp_path, BROKEN, "broken.db"))
    assert len(found) == 3, (
        "the reader does not notice three agent events signed with the "
        f"operator's token: {found}"
    )
    assert {row[2] for row in found} == {"ansible-provisioned"}


def test_every_agent_event_names_the_agent_that_ran(tmp_path):
    found = misattributed(_fixture(tmp_path, FIXED, "fixed.db"))
    assert not found, (
        "an agent session's events are recorded under a token that is not "
        f"the agent's own: {found}"
    )


def test_each_session_agent_has_a_principal_of_its_own(tmp_path):
    """The attribution above only holds while each agent HAS a token row named
    after it — otherwise the operator's bearer is the only one it can present,
    and the borrowing is forced rather than accidental."""
    db = _fixture(tmp_path, FIXED, "roster.db")
    con = sqlite3.connect(db)
    try:
        agents = {r[0] for r in con.execute("SELECT agent_name FROM agent_sessions")}
        principals = {r[0] for r in con.execute("SELECT name FROM api_tokens")}
    finally:
        con.close()
    assert agents <= principals, (
        f"agents with no api_tokens row of their own: {sorted(agents - principals)}"
    )


# ── 5. the runtime end: which variable the tool reads ────────────────────────

def test_the_wing_tool_prefers_the_agents_own_token():
    src = code_only((WING / "app/AgentKit/Tools/McpWingTool.php").read_text(encoding="utf-8"))
    assert "NOS_AGENT_WING_TOKEN" in src, (
        "McpWingTool no longer reads NOS_AGENT_WING_TOKEN — it is back to "
        "presenting whatever WING_API_TOKEN the daemon environment carried, "
        "which on the CLI path is the operator's admin bearer."
    )
    assert src.index("NOS_AGENT_WING_TOKEN") < src.index("WING_API_TOKEN"), (
        "WING_API_TOKEN is consulted before NOS_AGENT_WING_TOKEN. The "
        "operator token is always present on a supervised run, so it would "
        "always win and the per-agent principal would never be used."
    )
    assert re.search(r"error_log\(\s*\n?\s*'\[mcp-wing\] WARN", src), (
        "the fallback to the operator token is silent. It is allowed (a "
        "pre-converge estate has no per-agent secret yet) precisely because "
        "it announces itself; unannounced it is the original defect."
    )


def test_the_runner_mints_the_agents_token():
    src = (REPO / "tools/run-agent.sh").read_text(encoding="utf-8")
    assert "NOS_AGENT_WING_TOKEN" in src and "_wing_api_token" in src, (
        "tools/run-agent.sh no longer resolves the per-agent Wing bearer "
        "from ~/.nos/secrets.yml — nothing else on the CLI path can, and "
        "the export loop above it hands the agent the operator's token."
    )


# §5, A4 (2026-12-11): no agent presents the operator's token, on any path. Run
# for real: the tool over a mocked transport, the spawn with a recorder for the
# runner, the rows through the real init-db.php, provision-token.php, validate().

AUTOLOAD = WING / "vendor/autoload.php"
needs_vendor = pytest.mark.skipif(not AUTOLOAD.exists(), reason="wing vendor/autoload.php missing")
# display_errors=stderr: a vendor deprecation must not land in the JSON on stdout.
PHP = ["php", "-d", "display_errors=stderr"]

WING_TOOL_DRIVER = r"""
require $argv[1];
use GuzzleHttp\{Client, HandlerStack, Middleware};
use GuzzleHttp\Handler\MockHandler;
use GuzzleHttp\Psr7\Response;
$history = [];
$stack = HandlerStack::create(new MockHandler([new Response(200, [], '{}'), new Response(200, [], '{}')]));
$stack->push(Middleware::history($history));
$ctx = new App\AgentKit\Tools\ToolContext('s-uuid', 't-uuid', 'trace', 'span', 'agent:unit', 'tu-1');
$wing = (new App\AgentKit\Tools\McpWingReadTool(new Client(['handler' => $stack])))
    ->execute(['method' => 'GET', 'path' => '/api/v1/state'], $ctx);
$exec = (new App\AgentKit\Tools\ExecTool(new Client(['handler' => $stack])))->execute(['chain' => 'resolve x'], $ctx);
echo json_encode(['sent' => array_map(fn($h) => $h['request']->getHeaderLine('Authorization'), $history),
    'wing' => [$wing->isError, $wing->content], 'exec' => [$exec->isError, $exec->content]]);
"""


@php_only
@needs_vendor
def test_without_its_own_token_the_wing_tool_borrows_nothing():
    """(a) Only the operator's WING_API_TOKEN in the env, the state every UI
    start and every CLI run was in: nothing goes on the wire, and the refusal
    names the variable that is missing rather than a 401 from somewhere else."""
    proc = subprocess.run(
        [*PHP, "-r", WING_TOOL_DRIVER, str(AUTOLOAD)], capture_output=True, text=True, timeout=60,
        cwd=str(WING), env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                 "WING_API_TOKEN": "FAKE-operator-bearer"},
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["sent"] == [], f"a Wing tool presented a bearer it does not own: {got['sent']}"
    for tool in ("wing", "exec"):
        is_error, content = got[tool]
        assert is_error and "NOS_AGENT_WING_TOKEN" in content, f"{tool}: {content!r}"


SPAWN_HARNESS = r"""
require $argv[1];
[, , $dbPath, $agentsRoot, $recorder, $dump] = $argv;
class_exists(App\AgentKit\Agent::class);  // Agent.php also declares ToolSpec
putenv('WING_PHP_BIN=' . $recorder);
putenv('NOS_REPO_ROOT=' . dirname($agentsRoot, 3));
putenv('WING_API_TOKEN=FAKE-operator-bearer');
putenv('NOS_AGENT_WING_TOKEN=FAKE-inherited');
$conn = new Nette\Database\Connection('sqlite:' . $dbPath);
$cache = new Nette\Caching\Storages\DevNullStorage;
$structure = new Nette\Database\Structure($conn, $cache);
$db = new Nette\Database\Explorer($conn, $structure, new Nette\Database\Conventions\DiscoveredConventions($structure), $cache);
$tokens = new App\Model\TokenRepository($db);
$trigger = new App\AgentKit\OperatorTrigger(new App\AgentKit\AgentLoader($agentsRoot), $tokens);
$out = [];
foreach (['conductor' => 600, 'curator' => null, 'inspektor' => null] as $agent => $wall) {
  @unlink($dump);
  $res = $trigger->spawn($agent, 'agent:' . $agent, env: ['WING_API_TOKEN' => 'FAKE-passed-in'],
    limits: $wall === null ? null : ['wall_clock_s' => $wall]);
  for ($i = 0; $i < 100 && !(is_file($dump) && str_contains((string) file_get_contents($dump), "END\n")); $i++) usleep(50000);
  $env = [];
  foreach (explode("\n", (string) file_get_contents($dump)) as $line) {
    if (str_contains($line, '=')) { [$k, $v] = explode('=', $line, 2); $env[$k] = $v; }
  }
  $own = $env['NOS_AGENT_WING_TOKEN'] ?? null;
  $out[$agent] = ['uuid' => $res['session_uuid'], 'env' => (object) array_intersect_key($env,
      array_flip(['WING_API_TOKEN', 'NOS_AGENT_WING_TOKEN'])),
    'row' => $own === null ? null : $tokens->validate($own)];
}
echo json_encode($out);
"""


def _wing_db(tmp_path: Path) -> Path:
    """The real schema (init-db.php), converge rows by the real provision-token.php."""
    data = tmp_path / "data"
    data.mkdir()
    proc = subprocess.run([*PHP, str(INIT_DB), f"--data-dir={data}"],
                          capture_output=True, text=True, timeout=180, cwd=str(WING))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    db = data / "wing.db"
    for args in (["--name=conductor", "--scopes=wing.read", "--principal=agent:conductor",
                  "--cortex-verbs=get", "--cortex-namespaces=tax", "--cortex-tenants=default"],
                 ["--name=curator", "--scopes=wing.read", "--principal=agent:curator"],
                 ["--name=curator", "--deactivate"]):
        name = args[0].split("=", 1)[1]
        proc = subprocess.run([*PHP, str(WING / "bin/provision-token.php"), f"--db={db}",
                               f"--token=FAKE-converge-{name}", *args],
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    con = sqlite3.connect(db)
    # A wide session row for an agent with no converge row: never a source to copy from.
    con.execute("INSERT INTO api_tokens (token, name, created_by, scopes, active, expires_at) "
                "VALUES ('planted', 'inspektor', 'session:planted', 'wing.read,wing.write', 1, "
                "'2999-01-01T00:00:00Z')")
    con.commit()
    con.close()
    return db


def _spawn(tmp_path: Path) -> tuple[dict, Path]:
    db = _wing_db(tmp_path)
    dump = tmp_path / "child.env"
    recorder = tmp_path / "php"
    recorder.write_text(f"#!/bin/sh\n{{ /usr/bin/env; echo END; }} > '{dump}'\n", encoding="utf-8")
    recorder.chmod(0o755)
    proc = subprocess.run([*PHP, "-r", SPAWN_HARNESS, str(AUTOLOAD), str(db), str(REPO / "files/anatomy/agents"),
                           str(recorder), str(dump)],
                          capture_output=True, text=True, timeout=120, cwd=str(WING))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout), db


@php_only
@needs_vendor
def test_a_ui_started_child_carries_its_own_expiring_token(tmp_path):
    """(b) OperatorTrigger's child: an agent-scoped, expiring NOS_AGENT_WING_TOKEN
    and no WING_API_TOKEN, whatever the daemon env or the caller's extras held.
    No active converge row (curator deactivated, inspektor never minted) = no token."""
    import calendar
    import time
    got, _ = _spawn(tmp_path)
    for agent, seen in got.items():
        assert "WING_API_TOKEN" not in seen["env"], f"{agent}: the child inherited the operator's bearer"
        assert seen["env"].get("NOS_AGENT_WING_TOKEN") != "FAKE-inherited", f"{agent}: an inherited token passed"
    row = got["conductor"]["row"]
    assert row is not None, "the conductor child's token does not validate"
    assert row["principal"] == "agent:conductor" and row["name"] == "conductor"
    assert row["created_by"] == f"session:{got['conductor']['uuid']}"
    lapse = row["expires_at"]
    left = calendar.timegm(time.strptime(lapse, "%Y-%m-%dT%H:%M:%SZ")) - time.time()
    assert 0 < left <= 600 + 5, f"the session token lapses at {lapse}, not with the 600 s wall clock"
    assert "NOS_AGENT_WING_TOKEN" not in got["curator"]["env"], "a deactivated agent got a session token"
    assert "NOS_AGENT_WING_TOKEN" not in got["inspektor"]["env"], "minted without a converge row"


@php_only
@needs_vendor
def test_a_session_row_is_never_wider_than_its_converge_row(tmp_path):
    """(c) Every scope and cortex axis is the converge row's, and a re-mint of the
    converge row (provision-token.php DELETE-by-name) leaves the session row alone."""
    got, db = _spawn(tmp_path)
    con = sqlite3.connect(db)
    cols = "scopes, cortex_verbs, cortex_namespaces, cortex_tenants"
    try:
        converge = con.execute(f"SELECT {cols} FROM api_tokens WHERE name='conductor' "
                               "AND created_by='ansible'").fetchone()
        session = con.execute(f"SELECT {cols} FROM api_tokens WHERE created_by=?",
                              (f"session:{got['conductor']['uuid']}",)).fetchone()
        assert converge == ("wing.read", "get", "tax", "default") and session == converge, (converge, session)
        assert con.execute("SELECT COUNT(*) FROM api_tokens WHERE created_by LIKE 'session:%' "
                           "AND name='inspektor'").fetchone()[0] == 1, "a session row was copied"
    finally:
        con.close()
    proc = subprocess.run([*PHP, str(WING / "bin/provision-token.php"), f"--db={db}", "--token=FAKE-rotated",
                           "--name=conductor", "--scopes=wing.read", "--principal=agent:conductor"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "Updated" in proc.stdout, proc.stdout + proc.stderr
    con = sqlite3.connect(db)
    try:
        left = con.execute("SELECT COUNT(*) FROM api_tokens WHERE created_by=?",
                           (f"session:{got['conductor']['uuid']}",)).fetchone()[0]
    finally:
        con.close()
    assert left == 1, "a converge re-mint deleted a running agent's session row"


# ── 6. the other half: a principal Bone accepts ──────────────────────────────

PULSE_PKG = REPO / "files/anatomy/pulse"
BONE_TOOL = WING / "app/AgentKit/Tools/McpBoneTool.php"

vendor_only = pytest.mark.skipif(
    not (WING / "vendor/autoload.php").exists(),
    reason="wing composer vendor/ not installed on this runner",
)


class _StubToken(http.server.BaseHTTPRequestHandler):
    """Authentik's token endpoint, as much of it as the grant touches."""

    code = 200
    seen: list[str] = []

    def do_POST(self):  # noqa: N802
        _StubToken.seen.append(
            self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        )
        self.send_response(_StubToken.code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            b'{"error": "invalid_grant"}' if _StubToken.code >= 400
            else b'{"access_token": "FAKE-minted-agent-jwt", "token_type": "Bearer"}'
        )

    def log_message(self, *_):
        pass


@pytest.fixture()
def stub_authentik():
    _StubToken.seen = []
    srv = http.server.HTTPServer(("127.0.0.1", 0), _StubToken)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _mint(env: dict, home: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pulse.secrets", "--mint-token"],
        input=json.dumps(env), capture_output=True, text=True, timeout=30,
        env={"HOME": str(home), "PYTHONPATH": str(PULSE_PKG), "PATH": "/usr/bin:/bin"},
    )


def test_the_mint_returns_the_token_and_asks_for_the_agents_scopes(tmp_path, stub_authentik):
    """The pre-flight performs this exact grant and throws the token away.
    Requesting no scope is not a smaller version of this: Authentik grants
    only what is asked for, so an unscoped JWT 403s every scoped Bone call."""
    _StubToken.code = 200
    proc = _mint({
        "NOS_AUTHENTIK_URL": stub_authentik,
        "NOS_AGENT_CLIENT_ID": "nos-unit-agent",
        "NOS_AGENT_CLIENT_SECRET": "FAKE-unit-secret-value",
        "NOS_AGENT_SCOPES": "nos:state:read nos:security:read",
    }, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "FAKE-minted-agent-jwt", (
        f"--mint-token did not return the access_token: {proc.stdout!r}"
    )
    body = _StubToken.seen[0]
    assert "grant_type=client_credentials" in body
    assert "scope=nos%3Astate%3Aread+nos%3Asecurity%3Aread" in body, (
        "the grant requested no scopes — Authentik issues a JWT with an empty "
        f"scope claim and every require_scope() endpoint 403s. Sent: {body!r}"
    )


def test_a_refused_grant_prints_no_token(tmp_path, stub_authentik):
    """Run against the failing state: the caller EXPORTS what it reads, so a
    diagnostic on stdout would become a bearer."""
    _StubToken.code = 400
    proc = _mint({
        "NOS_AUTHENTIK_URL": stub_authentik,
        "NOS_AGENT_CLIENT_ID": "nos-unit-agent",
        "NOS_AGENT_CLIENT_SECRET": "FAKE-unit-secret-value",
    }, tmp_path)
    assert proc.returncode == 1, proc.stdout
    assert proc.stdout == "", f"a refusal wrote to stdout: {proc.stdout!r}"
    assert "FAKE-unit-secret-value" not in proc.stdout + proc.stderr


def test_the_preflight_still_verifies_the_credential(tmp_path, stub_authentik):
    """The mint shares the grant with `--token-preflight`; the refactor that
    joined them must not have changed what the pre-flight decides."""
    _StubToken.code = 400
    proc = subprocess.run(
        [sys.executable, "-m", "pulse.secrets", "--token-preflight"],
        input=json.dumps({
            "NOS_AUTHENTIK_URL": stub_authentik,
            "NOS_AGENT_CLIENT_ID": "nos-unit-agent",
            "NOS_AGENT_CLIENT_SECRET": "FAKE-unit-secret-value",
        }),
        capture_output=True, text=True, timeout=30,
        env={"HOME": str(tmp_path), "PYTHONPATH": str(PULSE_PKG), "PATH": "/usr/bin:/bin"},
    )
    assert proc.returncode == 1 and "nos-unit-agent" in proc.stderr


# The tool, driven for real over a mocked transport: what did it put on the
# wire. `$history` is Guzzle's own record of the sent request, so this cannot
# pass against a class that merely mentions the header in a comment.
BONE_TOOL_DRIVER = r"""
require '%(wing)s/vendor/autoload.php';
use GuzzleHttp\Client;
use GuzzleHttp\Handler\MockHandler;
use GuzzleHttp\HandlerStack;
use GuzzleHttp\Middleware;
use GuzzleHttp\Psr7\Response;
use App\AgentKit\Tools\McpBoneTool;
use App\AgentKit\Tools\ToolContext;

$history = [];
$stack = HandlerStack::create(new MockHandler([new Response(200, [], '{}')]));
$stack->push(Middleware::history($history));
$tool = new McpBoneTool(new Client(['handler' => $stack]));
$tool->execute(['path' => '/api/state/services'], new ToolContext(
    's-uuid', 't-uuid', 'trace', 'span', 'agent:unit', 'tu-1'));
echo json_encode(['auth' => $history[0]['request']->getHeaderLine('Authorization')]);
"""


def _drive_bone_tool(token: str | None) -> str:
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    if token is not None:
        env["NOS_AUTHENTIK_TOKEN"] = token
    proc = subprocess.run(
        ["php", "-r", BONE_TOOL_DRIVER % {"wing": WING}],
        capture_output=True, text=True, timeout=60, cwd=str(WING), env=env,
    )
    assert proc.returncode == 0, f"driving McpBoneTool failed:\n{proc.stderr}"
    return json.loads(proc.stdout)["auth"]


@php_only
@vendor_only
def test_the_bone_tool_presents_the_minted_token():
    assert _drive_bone_tool("FAKE-minted-agent-jwt") == "Bearer FAKE-minted-agent-jwt", (
        "McpBoneTool sent no (or a different) Authorization header while "
        "NOS_AUTHENTIK_TOKEN was set. Bone's require_scope() answers 401 to "
        "an anonymous caller, which is what the first bound night measured."
    )


@php_only
@vendor_only
def test_without_a_token_the_tool_is_anonymous_and_says_so():
    """The shipped state, run on purpose. Anonymous is allowed (Bone has
    unscoped endpoints) — silent is not: the WARN is what turns a 401 from a
    mystery into a missing export."""
    assert _drive_bone_tool(None) == ""
    src = code_only(BONE_TOOL.read_text(encoding="utf-8"))
    assert re.search(r"error_log\(\s*\n?\s*'\[mcp-bone\] WARN", src), (
        "the tokenless path is silent; a 401 then reads as a broken endpoint."
    )


def test_the_runner_mints_the_agents_authentik_token():
    src = (REPO / "tools/run-agent.sh").read_text(encoding="utf-8")
    assert "pulse_mint_agent_token" in src and "NOS_AUTHENTIK_TOKEN" in src, (
        "tools/run-agent.sh no longer mints the agent's Authentik token — the "
        "bound path is back to presenting nothing to Bone (§4 of the first "
        "bound night). The grant belongs to pulse/secrets.py; a second curl "
        "here would be the copy that agrees today and drifts tomorrow."
    )
