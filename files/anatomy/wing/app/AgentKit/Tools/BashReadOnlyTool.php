<?php

declare(strict_types=1);

namespace App\AgentKit\Tools;

use App\AgentKit\LLMClient\ToolSchema;

/**
 * Read-only shell command. Three security layers:
 *
 *  1. **Structured input** (A14.1, 2026-05-07). The LLM provides
 *     `{verb: string, args: string[]}` rather than a free-form command
 *     string. Tokenisation is sidestepped entirely; each argument has a
 *     hard boundary, audit rows record args verbatim, and shell
 *     metacharacter filtering becomes unnecessary because no shell is
 *     ever invoked.
 *
 *  2. **Array-form proc_open** (PHP 7.4+ POSIX). Calling
 *     `proc_open(["verb", ...args], ...)` bypasses /bin/sh entirely —
 *     PHP exec()s the binary directly. The original implementation
 *     used the string form, which delegates to `/bin/sh -c`, allowing
 *     any number of injection paths (newlines, backslash continuations,
 *     verb-rich payloads).
 *
 *  3. **Hardened verb whitelist + per-verb argv guards**. Verbs that
 *     re-enter shell or arbitrary subprocesses are dropped:
 *     awk, find, sed, php, perl, python, ruby, node, env, sudo, ssh,
 *     xargs, bash, sh, docker, curl, vim, nano, emacs.
 *     Two verbs survive with strict argv guards because the conductor
 *     self-test needs them:
 *       git      — no `-c`, no `--exec-path`, no `--ssh-command`,
 *                   no `--upload-pack`/`--receive-pack`/`--upload-archive`
 *       sqlite3  — no dot-commands (`.shell`, `.system`, `.read`),
 *                   `-readonly` flag forced, and run as `sqlite3 -safe`:
 *                   readfile/writefile/edit/ATTACH/load_extension are
 *                   refused inside the SQL (review 2026-12-11)
 *
 * The previous claim "the agent cannot pivot from this tool into
 * arbitrary shell" was structurally false (security review finding
 * A14.1). It is now structurally true: there is no shell, and the
 * remaining verbs cannot exec subprocesses with their permitted argv.
 *
 * Output is truncated to 8 KiB; runtime cap 30s; exit code in metadata.
 */
final class BashReadOnlyTool implements ToolInterface
{
    /**
     * Verbs that NEVER touch this tool — each can reach a shell or
     * exec arbitrary subprocesses given any argv. If an agent really
     * needs one of these capabilities, a dedicated tool with explicit
     * scope + argv design is the answer.
     */
    private const FORBIDDEN_VERBS = [
        'awk', 'find', 'sed', 'php', 'perl', 'python', 'python3',
        'ruby', 'node', 'deno', 'env', 'sudo', 'ssh', 'scp', 'rsync',
        'xargs', 'bash', 'sh', 'zsh', 'fish', 'dash', 'ksh',
        'docker', 'docker-compose', 'curl', 'wget',
        'vim', 'vi', 'nano', 'emacs', 'less', 'more',
        'systemctl', 'launchctl', 'su',
    ];

    /**
     * Allowed verbs. Order matters only for documentation; the runtime
     * uses a flip-set lookup.
     */
    private const ALLOWED_VERBS = [
        // file inspection
        'ls', 'cat', 'head', 'tail', 'stat', 'file', 'realpath', 'tree',
        // text search / count
        'grep', 'rg', 'wc',
        // structured data
        'jq',
        // identity / time / sysinfo
        'date', 'echo', 'printf', 'pwd', 'uname', 'whoami', 'id',
        // gated by per-verb argv guard below
        'git', 'sqlite3',
    ];

    /** git subcommands that only read; the first argument must be one of them. */
    private const GIT_READ_SUBCOMMANDS = [
        'status', 'log', 'show', 'diff', 'rev-parse', 'ls-files', 'ls-tree', 'blame', 'grep',
        'cat-file', 'shortlog', 'describe', 'rev-list', 'merge-base', 'name-rev',
    ];

    /**
     * Under $HOME (or absolute): what holds the estate's bearers and keys. Resolved, symlinks followed.
     * The launchd plists and systemd env files carry every daemon's secrets (review 2026-12-11).
     */
    private const SECRET_DIRS = ['.nos', '.ssh', '.gnupg', 'Library/LaunchAgents', '.config/systemd/user', '/etc/nos'];
    /** Inside a SECRET_DIRS entry and still readable: the estate checkout agents work from. */
    private const SECRET_DIR_EXCEPTIONS = ['.nos/estate'];
    /** ...except its gitignored secrets at the checkout root, and any *.env in it (global_password_prefix lives there). */
    private const ESTATE_SECRET_FILES = ['config.yml', 'credentials.yml', '.credentials.yml'];
    /** What grep/rg skip on every search, so a recursive search never opens the files above. */
    private const SEARCH_EXCLUDES = ['config.yml', 'credentials.yml', '.credentials.yml', '*.env'];

    private const MAX_OUTPUT_BYTES = 8192;
    private const MAX_RUNTIME_SECONDS = 30;
    private const MAX_ARGS = 32;
    private const MAX_ARG_LENGTH = 1024;

    /**
     * Standalone shell-operator tokens: never a legitimate single argv element,
     * only produced when a shell pipeline is written as separate args. Matched
     * on the WHOLE trimmed arg, so `a|b` inside one arg is not caught.
     */
    private const SHELL_OPERATORS = ['|', '||', '&&', ';', '>', '>>', '<', '&', '|&'];

    public function id(): string
    {
        return 'bash-read-only';
    }

    public function requiredScopes(): array
    {
        return ['bash.read'];
    }

    /**
     * The working directory, phrased for the model rather than for a log.
     *
     * Same resolution as the spawn site below, deliberately: a notice that
     * could disagree with the actual cwd would be worse than none.
     */
    private static function cwdNotice(): string
    {
        $root = getenv('NOS_REPO_ROOT');
        if (is_string($root) && $root !== '' && is_dir($root)) {
            return "Commands run with the working directory set to {$root} — " .
                'the nOS checkout. Prefer paths relative to it (`state/manifest.yml`, ' .
                '`docs/`, `files/anatomy/`). Absolute paths elsewhere on the host are ' .
                'allowed but are usually a sign of having guessed the wrong root: the ' .
                'deployed runtime under ~/wing, ~/stacks and ~/pulse is NOT the checkout ' .
                'and does not contain its documentation.';
        }
        return 'Commands inherit the daemon\'s own working directory — NOS_REPO_ROOT ' .
            'is unset, so relative paths do NOT resolve against the nOS checkout. ' .
            'Establish where you are before reading anything by path.';
    }

    public function schema(): ToolSchema
    {
        return new ToolSchema(
            name: 'bash_read_only',
            description: 'Run one read-only command directly via execve (no shell). ' .
                'Provide `verb` (one of the allowed binaries) and `args` (array of ' .
                'string arguments). Allowed verbs: ' . implode(', ', self::ALLOWED_VERBS) . '. ' .
                'Verbs `git` and `sqlite3` have additional argv guards (see metadata on rejected ' .
                'calls for the specific rule). For HTTP probes use mcp_wing or mcp_bone instead. ' .
                'Output > 8 KiB is truncated; runtime cap 30s. ' .
                '`grep`/`rg` skip files named config.yml, credentials.yml, .credentials.yml and *.env ' .
                '(the estate\'s secrets); `git grep` still searches the tracked ones. ' .
                // SAY WHERE THE MODEL IS STANDING. Measured 2026-08-17 on the
                // surveyor's first live run: the tool was correctly anchored to
                // the checkout, and the agent still spent its whole session
                // under ~/wing — `cat ~/wing/app/CLAUDE.md`, `ls ~/wing`,
                // `cat ~/wing/CLAUDE.md`, all absolute, all wrong. Nothing had
                // ever told it otherwise, so it reasoned from the only path it
                // had seen: the deployed location of its own definition. The
                // 2026-08-16 fix gave the TOOL an anchor; this gives the MODEL
                // one, which is a different problem with the same symptom.
                self::cwdNotice(),
            inputSchema: [
                'type' => 'object',
                'required' => ['verb'],
                'properties' => [
                    'verb' => [
                        'type' => 'string',
                        'description' => 'One of: ' . implode(', ', self::ALLOWED_VERBS),
                    ],
                    'args' => [
                        'type' => 'array',
                        'description' => 'String arguments. Each becomes a separate argv slot; ' .
                            'no shell expansion. Max 32 args, each max 1024 chars.',
                        'items' => ['type' => 'string'],
                    ],
                ],
            ],
        );
    }

    public function execute(array $input, ToolContext $context): ToolResult
    {
        $verb = $input['verb'] ?? null;
        $args = $input['args'] ?? [];

        if (!is_string($verb) || $verb === '') {
            return ToolResult::error('verb is required and must be a non-empty string');
        }
        if (!is_array($args)) {
            return ToolResult::error('args must be an array of strings');
        }
        if (count($args) > self::MAX_ARGS) {
            return ToolResult::error('too many args (max ' . self::MAX_ARGS . ')');
        }
        foreach ($args as $i => $a) {
            if (!is_string($a)) {
                return ToolResult::error("args[{$i}] must be a string");
            }
            if (strlen($a) > self::MAX_ARG_LENGTH) {
                return ToolResult::error("args[{$i}] exceeds " . self::MAX_ARG_LENGTH . ' chars');
            }
            if (strpos($a, "\0") !== false) {
                return ToolResult::error("args[{$i}] contains null byte");
            }
            // A LEGIBLE error for the shell habit, not a confusing one from the
            // verb. Measured 2026-09-04 (proposer session af942a1d): the model
            // sent `{verb: git, args: [log, "|", grep, X]}` and git answered
            // "unknown command '|'", which reads as its own failure rather than
            // "there is no shell here". A standalone operator token is NEVER a
            // legitimate single argv element — it only appears when a pipeline
            // was written as separate args. `a|b` inside ONE arg (a grep
            // pattern) is untouched; only the bare operator trips this.
            if (in_array(trim($a), self::SHELL_OPERATORS, true)) {
                return ToolResult::error(
                    "args[{$i}] is the shell operator '" . trim($a) . "', but this tool runs "
                    . "one command with no shell — pipes, redirects and `&&`/`;` do not work. "
                    . "Run the single command, then filter or combine its output in a "
                    . "follow-up call (e.g. `grep`/`sqlite3` on what the first returned)."
                );
            }
        }

        // Defence in depth: even though args go to execve directly, refuse
        // verbs in the forbidden list. Catches typo/aliasing in the
        // ALLOWED_VERBS list.
        if (in_array($verb, self::FORBIDDEN_VERBS, true)) {
            return ToolResult::error(
                "verb '{$verb}' is forbidden (shell-reentrant or arbitrary-exec capable). " .
                'Use a dedicated MCP tool for that capability.'
            );
        }
        if (!in_array($verb, self::ALLOWED_VERBS, true)) {
            return ToolResult::error(
                "verb '{$verb}' not in allowlist. Allowed: " . implode(', ', self::ALLOWED_VERBS)
            );
        }

        // Per-verb argv guards — applied AFTER allowlist check.
        $guardError = $this->guardArgs($verb, $args);
        if ($guardError !== null) {
            return ToolResult::error($guardError);
        }

        // Array-form proc_open: PHP exec()s the binary directly,
        // /bin/sh is NEVER spawned. Confirmed PHP 7.4+ on POSIX.
        //
        // A14.2 hardening: pass an EXPLICIT minimal environment instead of
        // inheriting FrankenPHP's full env. The wing daemon's env carries
        // ANTHROPIC_API_KEY / WING_API_TOKEN / BONE_SECRET; the spawned
        // child has no business seeing those. minimalEnv() whitelists
        // PATH/HOME/LANG/LC_ALL/LC_CTYPE/TZ/PWD/TMPDIR — anything else a
        // legitimate verb needs gets added explicitly here in code review.
        $descriptors = [
            0 => ['pipe', 'r'],
            1 => ['pipe', 'w'],
            2 => ['pipe', 'w'],
        ];
        [$argv, $env] = $this->spawnArgvEnv($verb, $args, $this->minimalEnv());
        // THE REPO, not wherever the daemon happens to live (2026-08-16).
        // cwd was null, so commands inherited Wing's own directory
        // (~/wing/app). Every agent task in this estate is written against the
        // CHECKOUT — `docs/llm/security/remediation-queue.json`,
        // `default.config.yml` — so every relative path missed, and the agent
        // paid to find out: a one-line-diff task spent 63,112 input tokens
        // exploring the filesystem before the ceiling stopped it, having read
        // nothing it was asked about. Falls back to inheriting when
        // NOS_REPO_ROOT is unset, which is the state the wrapper refuses to
        // start in.
        $cwd = getenv('NOS_REPO_ROOT');
        $cwd = (is_string($cwd) && $cwd !== '' && is_dir($cwd)) ? $cwd : null;
        $proc = proc_open($argv, $descriptors, $pipes, $cwd, $env);
        if (!is_resource($proc)) {
            return ToolResult::error('failed to spawn process for verb ' . $verb);
        }
        fclose($pipes[0]);

        $stdout = '';
        $stderr = '';
        $started = microtime(true);

        stream_set_blocking($pipes[1], false);
        stream_set_blocking($pipes[2], false);

        while (true) {
            $status = proc_get_status($proc);
            $stdout .= (string) stream_get_contents($pipes[1]);
            $stderr .= (string) stream_get_contents($pipes[2]);
            if (!$status['running']) {
                break;
            }
            if (microtime(true) - $started > self::MAX_RUNTIME_SECONDS) {
                proc_terminate($proc, 9);
                @fclose($pipes[1]);
                @fclose($pipes[2]);
                @proc_close($proc);
                return ToolResult::error(
                    'command timed out after ' . self::MAX_RUNTIME_SECONDS . 's',
                    ['verb' => $verb, 'duration_s' => self::MAX_RUNTIME_SECONDS],
                );
            }
            usleep(50_000);
        }

        fclose($pipes[1]);
        fclose($pipes[2]);
        $exitCode = proc_close($proc);
        $durationMs = (int) ((microtime(true) - $started) * 1000);

        $combined = $stdout . ($stderr !== '' ? "\n[stderr]\n" . $stderr : '');
        if (strlen($combined) > self::MAX_OUTPUT_BYTES) {
            $combined = substr($combined, 0, self::MAX_OUTPUT_BYTES) .
                "\n...[truncated; +" . (strlen($combined) - self::MAX_OUTPUT_BYTES) . ' bytes]';
        }
        // A FILESYSTEM IS NOT UTF-8 AND A CONVERSATION MUST BE.
        //
        // Measured 2026-08-17: the surveyor ran `tree ~/wing`, whose output
        // carried bytes that are not valid UTF-8. That single result then
        // killed the session on EVERY path — `json_encode` refuses the whole
        // request body, so the primary backend failed, the fallback failed
        // identically, and the run ended `stop_reason: error` after 13,054
        // input tokens. It also poisoned the audit: the `agent_tool_result`
        // row's result_json is the literal `0` that json_encode returns on
        // failure, so the one event that would explain the death is the one
        // event that did not record.
        //
        // The truncation above makes this WORSE by itself — an 8 KiB cut can
        // land mid-codepoint and manufacture invalid UTF-8 out of valid
        // output. So the substitution runs after it, and covers both causes.
        if (!mb_check_encoding($combined, 'UTF-8')) {
            $combined = mb_convert_encoding($combined, 'UTF-8', 'UTF-8');
            $combined .= "\n...[some bytes were not valid UTF-8 and were replaced]";
        }
        if ($combined === '') {
            $combined = "(no output, exit {$exitCode})";
        }

        return new ToolResult(
            content: $combined,
            isError: $exitCode !== 0,
            metadata: [
                'verb' => $verb,
                'argc' => count($args),
                'exit_code' => $exitCode,
                'duration_ms' => $durationMs,
            ],
        );
    }

    /**
     * The argv and env proc_open gets. For git, a repo-local config (a cloned or mounted repo) may
     * still name an fsmonitor, a hook or a diff driver: each is switched off on the command line,
     * which outranks it, and global/system config is never read.
     *
     * @param array<int, string> $args
     * @param array<string, string> $env
     * @return array{0: array<int, string>, 1: array<string, string>}
     */
    private function spawnArgvEnv(string $verb, array $args, array $env): array
    {
        // grep: leading, so BSD grep reads them as options (a GNU --include after them is refused in guardArgs()).
        // rg: last before any `--`, because the later glob wins and short flags cluster (`-ig '*.yml'`).
        // ponytail: by base name, so a tracked tests/config.yml is skipped too; `git grep` searches it.
        if ($verb === 'grep') {
            return [array_merge(['grep'], array_map(static fn (string $x) => '--exclude=' . $x, self::SEARCH_EXCLUDES), $args), $env];
        }
        if ($verb === 'rg') {
            $end = array_search('--', $args, true);
            $end = $end === false ? count($args) : $end;
            $globs = array_map(static fn (string $x) => '--glob=!' . $x, self::SEARCH_EXCLUDES);
            return [array_merge(['rg'], array_slice($args, 0, $end), $globs, array_slice($args, $end)), $env];
        }
        // sqlite3: -safe first. -readonly guards the db, not the file system the SQL reaches:
        // readfile() read ~/.nos/secrets.yml and writefile() wrote anywhere (review 2026-12-11).
        if ('sqlite3' === $verb) {  // reversed: test_security_agentkit_a141 takes the first verb test as guardArgs()
            return [array_merge(['sqlite3', '-safe'], $args), $env];
        }
        if ($verb !== 'git') {
            return [array_merge([$verb], $args), $env];
        }
        return [
            array_merge(['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                '-c', 'core.pager=cat', '-c', 'diff.external=', '-c', 'core.sshCommand=false'], $args),
            $env + ['GIT_CONFIG_GLOBAL' => '/dev/null', 'GIT_CONFIG_NOSYSTEM' => '1',
                'GIT_PAGER' => 'cat', 'GIT_TERMINAL_PROMPT' => '0'],
        ];
    }

    /**
     * A path argument (bare, `--flag=path` or `~/…`) that resolves into a SECRET_DIRS entry, or for a
     * recursive search one that contains it. Unresolvable arguments (patterns, SQL) are not paths.
     *
     * @param array<int, string> $args
     */
    private function secretPathRefusal(string $verb, array $args): ?string
    {
        $home = getenv('HOME');
        if (!is_string($home) || $home === '') {
            return null;
        }
        $secrets = $allowed = [];
        foreach (self::SECRET_DIRS as $d) {
            $p = str_starts_with($d, '/') ? $d : $home . '/' . $d;
            array_push($secrets, $p, realpath($p) ?: $p); // both spellings: /etc is /private/etc on macOS
        }
        foreach (self::SECRET_DIR_EXCEPTIONS as $d) {
            $allowed[] = realpath($home . '/' . $d) ?: $home . '/' . $d;
        }
        $inside = static fn (string $p, string $dir): bool => $p === $dir || str_starts_with($p, $dir . '/');
        $cwd = getenv('NOS_REPO_ROOT');
        $cwd = (is_string($cwd) && $cwd !== '') ? $cwd : (getcwd() ?: '/');
        $recursive = in_array($verb, ['grep', 'rg', 'tree'], true);
        foreach ($args as $i => $a) {
            if (str_starts_with($a, '-')) {
                $eq = strpos($a, '=');
                if ($eq === false) {
                    continue;
                }
                $a = substr($a, $eq + 1);
            }
            if (str_starts_with($a, '~/') || $a === '~') {
                $a = $home . substr($a, 1);
            }
            $abs = str_starts_with($a, '/') ? $a : $cwd . '/' . $a;
            $real = realpath($abs);
            if ($real === false) {
                // Not there (yet): an absolute path is still judged by its spelling, so /etc/nos/x reads
                // as refused rather than "no such file". Relative args are patterns as often as paths.
                if (str_starts_with($a, '/')) {
                    foreach ($secrets as $s) {
                        if ($inside($abs, $s)) {
                            return "args[{$i}] reaches {$s}, which holds the estate's secrets; agents do not read it";
                        }
                    }
                }
                continue;
            }
            foreach ($allowed as $ok) {
                if ($inside($real, $ok)) {
                    if (in_array(substr($real, strlen($ok) + 1), self::ESTATE_SECRET_FILES, true) || str_ends_with($real, '.env')) {
                        return "args[{$i}] is {$real}, the estate's gitignored secrets; agents do not read it";
                    }
                    continue 2;
                }
            }
            foreach ($secrets as $s) {
                if ($inside($real, $s) || ($recursive && str_starts_with($s, rtrim($real, '/') . '/'))) {
                    return "args[{$i}] reaches {$s}, which holds the estate's secrets; agents do not read it";
                }
            }
        }
        return null;
    }

    /**
     * A grep --include or rg -g/--glob/--iglob that would select a SEARCH_EXCLUDES file: GNU grep and rg let
     * the later glob win over the excludes spawnArgvEnv() puts first.
     *
     * @param array<int, string> $args
     */
    private function reIncludeRefusal(string $verb, array $args): ?string
    {
        $opts = ['grep' => ['--include'], 'rg' => ['-g', '--glob', '--iglob']][$verb] ?? [];
        foreach ($args as $i => $a) {
            // GNU grep takes a unique prefix of a long option: `--inc=*.yml` is --include.
            $name = explode('=', $a, 2)[0];
            if ($verb === 'grep' && strlen($name) > 3 && str_starts_with('--include', $name)) {
                $a = '--include' . substr($a, strlen($name));
            }
            foreach ($opts as $o) {
                $glob = match (true) {
                    $a === $o => $args[$i + 1] ?? '',
                    str_starts_with($a, $o . '=') => substr($a, strlen($o) + 1),
                    $o === '-g' && str_starts_with($a, '-g') => substr($a, 2),
                    default => null,
                };
                if ($glob === null || str_starts_with($glob, '!')) {
                    continue;
                }
                foreach (['config.yml', 'credentials.yml', '.credentials.yml', 'x.env'] as $name) {
                    if (fnmatch($glob, $name, FNM_CASEFOLD)) {
                        return "{$verb}: arg #{$i} selects {$name}, the estate's gitignored secrets; narrow the glob";
                    }
                }
            }
        }
        return null;
    }

    /**
     * Whitelisted env vars passed to the spawned process. Everything
     * else (incl. secrets like ANTHROPIC_API_KEY / WING_API_TOKEN /
     * BONE_SECRET) is dropped. A14.2 hardening — see proc_open() call
     * site for rationale.
     *
     * @return array<string, string>
     */
    private function minimalEnv(): array
    {
        $allowed = ['PATH', 'HOME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'PWD', 'TMPDIR'];
        $env = [];
        foreach ($allowed as $name) {
            $value = getenv($name);
            if (is_string($value) && $value !== '') {
                $env[$name] = $value;
            }
        }
        // PATH must always exist or proc_open can't resolve the verb.
        if (!isset($env['PATH'])) {
            $env['PATH'] = '/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin';
        }
        return $env;
    }

    /**
     * Per-verb argv allowlist. Returns null on success, error string on
     * rejection. The conductor's self-test only needs `git status / log`
     * and `sqlite3 -readonly` SELECT queries; everything beyond that is
     * blocked.
     *
     * @param array<int, string> $args
     */
    private function guardArgs(string $verb, array $args): ?string
    {
        // 2026-11-03 review: any path argument reached ~/.nos/secrets.yml (every bearer) and a
        // symlink in the repo did too. Resolved paths into these dirs are refused for every verb;
        // a recursive search may not start above them either.
        $secretRefusal = $this->secretPathRefusal($verb, $args);
        if ($secretRefusal !== null) {
            return $secretRefusal;
        }
        $reInclude = $this->reIncludeRefusal($verb, $args);
        if ($reInclude !== null) {
            return $reInclude;
        }
        if ($verb === 'rg') {
            foreach ($args as $i => $a) {
                foreach (['--pre', '--pre-glob', '-L', '--follow'] as $bad) {
                    if ($a === $bad || str_starts_with($a, $bad . '=')) {
                        return "rg: arg #{$i} '{$bad}' is refused (--pre runs a program; --follow leaves the tree)";
                    }
                }
            }
            return null;
        }
        if ($verb === 'grep') {
            foreach ($args as $i => $a) {
                if ($a === '-R' || $a === '--dereference-recursive' || (preg_match('/^-[A-Za-z]*R/', $a) === 1 && !str_starts_with($a, '--'))) {
                    return "grep: arg #{$i} follows symlinks (-R); use -r";
                }
            }
            return null;
        }
        if ($verb === 'tree') {
            foreach ($args as $i => $a) {
                if ($a === '-o' || str_starts_with($a, '-o') && !str_starts_with($a, '--')) {
                    return "tree: arg #{$i} '-o' writes a file; refused";
                }
            }
            return null;
        }
        if ($verb === 'git') {
            // 2026-11-03: flags alone were guarded and no subcommand: `git config --global
            // core.fsmonitor <cmd>` wrote ~/.gitconfig and the next `git status` ran <cmd>. Only
            // read subcommands, first; global/system config is never read (GIT_CONFIG_* in run()).
            // Leading `--no-pager` and `-C <dir>` (agents read the estate checkout that way); the
            // dir itself went through secretPathRefusal() above.
            $k = 0;
            while (($args[$k] ?? '') === '--no-pager' || ($args[$k] ?? '') === '-C') {
                $k += ($args[$k] === '-C') ? 2 : 1;
            }
            $sub = $args[$k] ?? '';
            if (!in_array($sub, self::GIT_READ_SUBCOMMANDS, true)) {
                return "git: subcommand '{$sub}' is not a read subcommand. Allowed (first arg): "
                    . implode(', ', self::GIT_READ_SUBCOMMANDS);
            }
            foreach ($args as $i => $a) {
                // --no-index reads any file or tree off the index (`git diff --no-index ~ /dev/null`), and
                // --no-exclude-standard makes `git grep --untracked` open the gitignored secrets. git takes a
                // unique prefix of a long option (`--no-exc`), so any prefix past `--no-` is refused.
                $name = explode('=', $a, 2)[0];
                if (strlen($name) > 5 && (str_starts_with('--no-index', $name) || str_starts_with('--no-exclude-standard', $name))) {
                    return "git: arg #{$i} '{$a}' reads files git does not track; refused";
                }
                foreach (['--output', '--ext-diff', '--textconv', '-O', '--open-files-in-pager', '--exec'] as $bad) {
                    if ($a === $bad || str_starts_with($a, $bad . '=') || ($bad === '-O' && str_starts_with($a, '-O'))) {
                        return "git: arg #{$i} '{$bad}' writes a file or runs a program; refused";
                    }
                }
            }
            // Forbid flags that exec arbitrary commands or change git's
            // exec behavior.
            $forbiddenPrefixes = [
                '-c',                  // -c alias.x=!cmd, -c core.sshCommand=...
                '--exec-path',         // --exec-path=DIR overrides binary location
                '--ssh-command',
                '--upload-pack',
                '--receive-pack',
                '--upload-archive',
                '--config-env',
            ];
            foreach ($args as $i => $a) {
                foreach ($forbiddenPrefixes as $bad) {
                    if ($a === $bad || str_starts_with($a, $bad . '=')) {
                        return "git: arg #{$i} starts with forbidden flag '{$bad}' " .
                            '(security review A14.1 — exec-capable git flags blocked)';
                    }
                }
                // Block git aliases that start with `!` (shell-out aliases)
                if (str_starts_with($a, '!')) {
                    return "git: arg #{$i} starts with '!' (alias shell-out blocked)";
                }
            }
            return null;
        }

        if ($verb === 'sqlite3') {
            // Refuse dot-commands (.shell, .system, .read, .import, ...).
            // Force `-readonly` so the agent cannot mutate wing.db.
            //
            // A14.2 hardening — also block flags that load init scripts or
            // engage the archive (sqlar) subsystem, both of which could
            // become exploit vectors if a future tool ever grants write
            // access to a known-path file. Cheap to add now, structurally
            // correct.
            $hasReadonly = false;
            foreach ($args as $i => $a) {
                if (str_starts_with($a, '.')) {
                    return "sqlite3: arg #{$i} starts with '.' (dot-commands blocked — " .
                        'covers .shell, .system, .read, .import; security review A14.1)';
                }
                if ($a === '-cmd' || $a === '--cmd') {
                    return "sqlite3: arg #{$i} is -cmd (sqlite3 dot-commands via -cmd blocked)";
                }
                // A14.2: block init-script flags. -init <file> runs the file at
                // startup, and that file can contain dot-commands (.shell etc.)
                // even with -readonly on the DB.
                if ($a === '-init' || $a === '--init') {
                    return "sqlite3: arg #{$i} is -init (init scripts blocked; A14.2)";
                }
                // A14.2: block sqlar archive mode flags. -A engages the archive
                // subsystem which can write filesystem files when used with
                // -c/-x/-u; sqlar create/extract/update is a write primitive.
                if ($a === '-A' || $a === '--archive') {
                    return "sqlite3: arg #{$i} is -A/--archive (sqlar disabled; A14.2)";
                }
                // A14.2: block zip alias for the same reason.
                if ($a === '-zip' || $a === '--zip') {
                    return "sqlite3: arg #{$i} is -zip (zip subsystem disabled; A14.2)";
                }
                if ($a === '-unsafe-testing' || $a === '--unsafe-testing') {
                    return "sqlite3: arg #{$i} is -unsafe-testing (safe mode is forced)";
                }
                if ($a === '-readonly' || $a === '--readonly') {
                    $hasReadonly = true;
                }
            }
            if (!$hasReadonly) {
                return "sqlite3: '-readonly' flag is required (no mutating queries from agents)";
            }
            return null;
        }

        return null;
    }
}
