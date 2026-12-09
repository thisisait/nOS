"""An approval an agent can grant itself is decoration, not a gate.

THE PROPERTY. `agent_questions.reply_token` authorises answering exactly one
question. `AgentQuestionRepository::ask()` returns it in plaintext exactly once;
`InboxPresenter` hands that copy straight to the notification, which carries it
to a human. If the token ever reached the MODEL — in a ToolResult, in a log
line, in an error message — the agent would hold the credential that approves
its own request, and every `ask_operator` call would be a formality.

WHY IT NEEDED A DEDICATED TOOL rather than `mcp_wing`. `McpWingTool` is
GET/POST over the whole `/api/v1/*` surface and returns up to 16 KiB of the
response body verbatim. `POST /api/v1/inbox/questions` legitimately answers with
`{uuid, reply_token}` — so an agent holding `mcp-wing` can file a question and
read its own token out of the response. That is not hypothetical: it is what
would have happened if `ask_operator` had been a prompt convention instead of a
tool. `AskOperatorTool` talks to the repository directly and drops the token.

WHAT THIS FILE CANNOT DO, said plainly so a green run is not over-read: it
cannot stop an agent that has been GIVEN `mcp-wing` from calling the inbox
endpoint itself. That is a capability-scope decision in each `agent.yml`, not a
code path — the last test here states the exposure rather than pretending to
close it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "files/anatomy/wing/app/AgentKit/Tools/AskOperatorTool.php"
PRESENTER = REPO / "files/anatomy/wing/app/Presenters/Api/InboxPresenter.php"
NEON = REPO / "files/anatomy/wing/app/config/common.neon"


def tool_src() -> str:
    return TOOL.read_text(encoding="utf-8")


def execute_body() -> str:
    src = tool_src()
    return src[src.find("public function execute") :]


def test_the_token_never_enters_a_tool_result():
    """No ToolResult may carry the reply token, by any route."""
    body = execute_body()
    results = re.findall(r"ToolResult::(?:ok|error)\((.*?)\);", body, re.S)
    assert results, "no ToolResult returns found — has execute() been rewritten?"
    for r in results:
        assert "reply_token" not in r, (
            "a ToolResult mentions reply_token. The model must never receive "
            "the credential that answers its own question — an agent that can "
            "approve itself has not been gated, it has been decorated."
        )
    # $made holds the token; returning the whole array would leak it wholesale.
    assert not re.search(r"ToolResult::ok\(\s*\$made", body), (
        "execute() returns the raw ask() result, which contains reply_token."
    )


def test_the_token_is_explicitly_discarded():
    """Not merely unused — dropped, on purpose, where a reader will see it."""
    body = execute_body()
    assert "unset($made)" in body, (
        "AskOperatorTool does not explicitly discard the ask() result holding "
        "the reply token. 'We happen not to use it' decays into 'we used it' "
        "the first time someone adds a debug line; the discard is the record "
        "of the decision."
    )


def code_only(php: str) -> str:
    """PHP with comments removed.

    The first version of the test below searched the whole file for
    `/api/v1/inbox` and failed on the docblock that EXPLAINS why the tool does
    not use it. A gate that cannot tell an explanation from an implementation
    punishes the documentation the estate keeps asking for.
    """
    php = re.sub(r"/\*.*?\*/", "", php, flags=re.S)
    php = re.sub(r"^\s*//.*$", "", php, flags=re.M)
    return php


def test_the_tool_does_not_reach_the_inbox_over_http():
    """Direct repository call, not mcp_wing — the response body carries the token."""
    src = tool_src()
    assert "AgentQuestionRepository" in src, (
        "AskOperatorTool no longer depends on the repository directly."
    )
    code = code_only(src)
    for over_http in ("/api/v1/inbox", "McpWingTool", "HttpClient"):
        assert over_http not in code, (
            f"AskOperatorTool CODE references `{over_http}`. Going through the "
            "HTTP endpoint puts the reply token in a response body the model "
            "can read. The tool exists precisely to avoid that."
        )


def test_pending_is_stated_to_be_neither_yes_nor_no():
    """The misreading that would make this tool dangerous.

    'Nobody answered yet' has two plausible completions — proceed, or refuse —
    and both are wrong. The result must say so in words, because the model
    reads words, not intentions.
    """
    body = execute_body()
    pending = body[body.rfind("PENDING") :]
    assert "NOT approval" in pending and "NOT refusal" in pending, (
        "the PENDING ToolResult no longer says that pending is neither "
        "approval nor refusal. An LLM will otherwise pick one."
    )
    schema = tool_src()
    assert "PENDING" in schema[: schema.find("public function execute")], (
        "the tool DESCRIPTION does not warn about PENDING. The description is "
        "what the model reads before deciding to call the tool at all."
    )


def test_the_wait_cannot_outlive_the_run():
    """A long inline wait does not suspend a run — it gets the run killed.

    A Pulse-triggered session carries max_runtime_s (default 300) after which
    the daemon SIGKILLs it, losing the session, its context and its audit
    trail, while the question sits open with nobody aware the asker is gone.
    """
    src = tool_src()
    m = re.search(r"MAX_WAIT_SECONDS\s*=\s*(\d+)", src)
    assert m, "AskOperatorTool no longer declares MAX_WAIT_SECONDS"
    assert int(m.group(1)) <= 120, (
        f"MAX_WAIT_SECONDS is {m.group(1)}s. The default Pulse runtime budget "
        "is 300 s and the wait is only one part of a turn."
    )
    assert "min(self::MAX_WAIT_SECONDS" in src, (
        "the caller-supplied wait_seconds is not clamped to MAX_WAIT_SECONDS — "
        "the constant then documents a limit nothing enforces."
    )


def test_the_tool_is_registered_and_scoped():
    neon = NEON.read_text(encoding="utf-8")
    assert "register(@App\\AgentKit\\Tools\\AskOperatorTool)" in neon, (
        "AskOperatorTool is not registered in the ToolRegistry factory — an "
        "agent declaring it would fail at session start."
    )
    assert "App\\Model\\AgentQuestionRepository" in neon, (
        "AgentQuestionRepository is not a registered service, so neither the "
        "tool nor InboxPresenter can be autowired."
    )
    src = tool_src()
    scopes = src[src.find("public function requiredScopes") :][:300]
    assert "inbox.ask" in scopes, (
        "the tool declares no inbox-specific scope, so any agent with generic "
        "mcp.tool_use could ask questions in an operator's name."
    )


def test_the_mcp_wing_exposure_is_recorded_not_hidden():
    """State what is still open rather than implying it is closed.

    Nothing here prevents an agent that has been given `mcp-wing` from POSTing
    to the inbox endpoint and reading its own token. That is a per-agent
    capability decision. A gate that quietly ignored it would read as coverage.
    """
    src = tool_src()
    assert "mcp_wing" in src or "mcp-wing" in src, (
        "AskOperatorTool's docblock no longer records that mcp_wing can reach "
        "the same endpoint and read the token. The exposure did not go away "
        "because the note did."
    )


# ── a reply-token answer is recorded via=token, whatever the caller claims (row wing-token-answer-is-not-a-ruling) ──
# POST /api/v1/inbox/questions returns the token to whoever filed it, so a token answer may be the
# asker's own: it must never read as a face or medulla ruling. Real presenters + SQLite.

WING = REPO / "files/anatomy/wing"
AUTOLOAD = WING / "vendor/autoload.php"

_TOKEN_HARNESS = r"""
$composer = require $argv[1];
$home = dirname(realpath($argv[1]), 2);
spl_autoload_register(function ($c) use ($composer, $home) {   // this tree's app/, even with vendor symlinked
  $own = getcwd() . '/app/' . str_replace('\\', '/', substr($c, 4)) . '.php';
  $f = realpath((string) $composer->findFile($c));
  if (str_starts_with($c, 'App\\') && is_file($own)) require $own;
  elseif ($f && str_starts_with($f, $home . '/app/')) require getcwd() . substr($f, strlen($home));
}, prepend: true);
$pdo = new Nette\Database\Connection('sqlite:' . $argv[2]);
$pdo->query('INSERT INTO api_tokens', ['token' => hash('sha256', 'op'), 'name' => 'ops-script', 'scopes' => 'wing.operator,wing.write', 'active' => 1]);
$cache = new Nette\Caching\Storages\DevNullStorage;
$structure = new Nette\Database\Structure($pdo, $cache);
$db = new Nette\Database\Explorer($pdo, $structure, new Nette\Database\Conventions\DiscoveredConventions($structure), $cache);
$questions = new App\Model\AgentQuestionRepository($db, new App\Model\EventRepository($db), new App\Model\NotificationRepository($db));
$call = function (string $action, array $params, array $body) use ($questions, $db) {
  $p = new App\Presenters\Api\InboxPresenter($questions);
  $p->tokenRepo = new App\Model\TokenRepository($db);
  $p->autoCanonicalize = false;
  $res = new Nette\Http\Response;
  $p->injectPrimary(new Nette\Http\Request(new Nette\Http\UrlScript('http://wing/api'), headers: ['authorization' => 'Bearer op'],
    method: 'POST', rawBodyCallback: fn () => json_encode($body)), $res);
  $r = $p->run(new Nette\Application\Request('Api:Inbox', 'POST', ['action' => $action] + $params));
  return ['code' => $res->getCode(), 'payload' => $r instanceof Nette\Application\Responses\JsonResponse ? $r->getPayload() : null];
};
$out = [];
foreach (['face', 'medulla'] as $claimed) {
  $asked = $call('questions', [], ['agent_name' => 'conductor', 'prompt' => "self-ask {$claimed}"]);
  $uuid = $asked['payload']['uuid'] ?? '';
  $answered = $call('answer', ['uuid' => $uuid], ['reply_token' => $asked['payload']['reply_token'] ?? '', 'answer' => 'yes', 'answered_by' => 'alice', 'via' => $claimed]);
  $out[] = ['asked' => $asked['code'], 'answered' => $answered, 'row' => (array) $pdo->fetch('SELECT status, answered_via FROM agent_questions WHERE uuid = ?', $uuid),
    'event_via' => $pdo->fetchField("SELECT json_extract(result_json, '$.via') FROM events WHERE actor_action_id = ? AND type = 'agent_approval_decision'", $uuid)];
}
echo json_encode($out);
"""


@pytest.mark.skipif(not shutil.which("php"), reason="php runs Wing")
@pytest.mark.skipif(not AUTOLOAD.exists(), reason="wing vendor/autoload.php missing (composer install)")
def test_a_token_answer_never_claims_a_face_or_medulla_ruling(tmp_path):
    subprocess.run(["php", str(WING / "bin/init-db.php"), f"--data-dir={tmp_path}"], capture_output=True, check=True, timeout=60)
    r = subprocess.run(["php", "-d", "error_reporting=E_ALL", "-r", _TOKEN_HARNESS, str(AUTOLOAD), str(tmp_path / "wing.db")],
                       capture_output=True, text=True, timeout=120, cwd=WING, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    for got in json.loads(r.stdout):
        assert got["asked"] == 201 and got["answered"]["code"] == 200, f"the token path was not reached: {got}"
        assert got["row"] == {"status": "answered", "answered_via": "token"}, (
            f"a reply-token answer was recorded as the caller claimed it: {got}. The filer holds the "
            "token, so the asker could stamp its own answer as the operator's face or medulla ruling.")
        assert got["event_via"] == "token", f"the decision event carries the caller's via: {got}"
