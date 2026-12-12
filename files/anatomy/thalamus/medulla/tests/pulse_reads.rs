//! The auth table of the medulla's Pulse reads: BaseApiPresenter::startup()'s outcomes and error
//! words for a GET (tests/anatomy/test_medulla_serves_pulse_reads.py runs PHP beside it).
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::process::{Child, Command, Stdio};

struct Served(Child, u16);

impl Drop for Served {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

const SECRET: &str = "s3cr3t-value-must-not-leak";

fn serve(name: &str) -> (Served, std::path::PathBuf) {
    serve_with(name, &[])
}

fn serve_with(name: &str, env: &[(&str, &str)]) -> (Served, std::path::PathBuf) {
    let dir = std::env::temp_dir().join(format!("medulla-pulse-reads-{}-{name}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let db = dir.join("wing.db");
    let _ = std::fs::remove_file(&db);
    let c = rusqlite::Connection::open(&db).unwrap();
    c.execute_batch(&format!(
        "CREATE TABLE api_tokens (id INTEGER PRIMARY KEY, token TEXT, name TEXT, active INTEGER, scopes TEXT);
         CREATE TABLE pulse_jobs (id TEXT PRIMARY KEY, plugin_name TEXT, job_name TEXT, env_json TEXT NOT NULL DEFAULT '{{}}',
           findings_exit_codes TEXT, removed_at TEXT);
         CREATE TABLE pulse_runs (run_id TEXT PRIMARY KEY, job_id TEXT, fired_at TEXT, finished_at TEXT, exit_code INTEGER,
           duration_ms INTEGER, stderr_tail TEXT);
         INSERT INTO pulse_jobs VALUES ('p:a', 'p', 'a', '{{\"WING_API_TOKEN\":\"{SECRET}\",\"PLAIN\":\"x\"}}', NULL, NULL);
         INSERT INTO pulse_runs VALUES ('r1', 'p:a', '2026-10-25T10:00:00+00:00', NULL, NULL, NULL, NULL);"
    ))
    .unwrap();
    // Port 0 and the address medulla prints, as tests/metrics.rs: a released port can go to the other test.
    let child = Command::new(env!("CARGO_BIN_EXE_medulla"))
        .args(["wing", "serve", "--db", db.to_str().unwrap(), "--port", "0"])
        .env("NOS_HALT_FILE", dir.join("halt"))
        .env_remove("NOS_DELEGATION_JWKS")
        .env_remove("NOS_TRUST_DOMAIN")
        .env_remove("WING_DELEGATION_REQUIRED")
        .envs(env.iter().copied())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut served = Served(child, 0); // owned first: a panic below still kills and waits
    let (mut out, mut line) = (BufReader::new(served.0.stdout.take().unwrap()), String::new());
    out.read_line(&mut line).unwrap();
    std::thread::spawn(move || std::io::copy(&mut out, &mut std::io::sink()));
    let port = line.trim().rsplit(':').next().and_then(|p| p.parse().ok())
        .unwrap_or_else(|| panic!("medulla wing serve never listened: {line:?}"));
    served.1 = port;
    (served, db)
}

fn token(db: &std::path::Path, plain: &str, name: &str, scopes: Option<&str>, active: i64) {
    let c = rusqlite::Connection::open(db).unwrap();
    c.execute("INSERT INTO api_tokens (token, name, active, scopes) VALUES (?, ?, ?, ?)",
        rusqlite::params![sha256_hex(plain), name, active, scopes]).unwrap();
}

fn sha256_hex(s: &str) -> String {
    ring::digest::digest(&ring::digest::SHA256, s.as_bytes()).as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

fn get(port: u16, path: &str, headers: &[(&str, &str)]) -> (u16, String) {
    let mut s = TcpStream::connect(("127.0.0.1", port)).unwrap();
    let extra: String = headers.iter().map(|(k, v)| format!("{k}: {v}\r\n")).collect();
    write!(s, "GET {path} HTTP/1.1\r\nHost: x\r\n{extra}\r\n").unwrap();
    let mut out = String::new();
    s.read_to_string(&mut out).unwrap();
    let code = out[9..12].parse().unwrap();
    (code, out.split_once("\r\n\r\n").unwrap().1.to_owned())
}

#[test]
fn the_auth_table_is_phps() {
    let (s, db) = serve("auth");
    for (plain, name, scopes, active) in [
        ("read", "conductor", Some("wing.read"), 1), ("write", "cortex-executor", Some("wing.write"), 1),
        ("null", "scout", None, 1), ("blank", "blank", Some(" , "), 1), ("halt", "wing-halt", Some("wing.halt"), 1),
        ("gone", "retired", Some("wing.read"), 0), ("bff", "face-bff", Some("wing.operator,wing.write"), 1),
        ("thal", "thalamus", Some("wing.write"), 1),
        ("answer", "wing-answer", Some("wing.answer,wing.write"), 1),
    ] {
        token(&db, plain, name, scopes, active);
    }
    // A lapsed row is refused as Wing's TokenRepository refuses it (expires_at, ISO-8601 UTC; unparseable = lapsed).
    let c = rusqlite::Connection::open(&db).unwrap();
    c.execute_batch("ALTER TABLE api_tokens ADD COLUMN expires_at TEXT").unwrap();
    token(&db, "lapsed", "agent-session", Some("wing.read"), 1);
    token(&db, "garbled", "agent-session", Some("wing.read"), 1);
    token(&db, "leased", "agent-session", Some("wing.read"), 1);
    c.execute_batch(&format!(
        "UPDATE api_tokens SET expires_at = '2026-01-01T00:00:00Z' WHERE token = '{}';
         UPDATE api_tokens SET expires_at = 'soon' WHERE token = '{}';
         UPDATE api_tokens SET expires_at = '2999-01-01T00:00:00Z' WHERE token = '{}';",
        sha256_hex("lapsed"), sha256_hex("garbled"), sha256_hex("leased"))).unwrap();
    let missing = "Missing or invalid Authorization header. Use: Authorization: Bearer <token>";
    let t1 = "This estate-wide read is Tier 1 (nos-providers or nos-admins) only";
    let thal = "the thalamus token speaks for a person only to start or stop an agent session and read it";
    let cases: &[(&[(&str, &str)], u16, &str)] = &[
        (&[], 401, missing),
        (&[("Authorization", "bearer read")], 401, missing),
        (&[("Authorization", "Bearer nope")], 401, "Invalid or inactive API token"),
        (&[("Authorization", "Bearer gone")], 401, "Invalid or inactive API token"),
        (&[("Authorization", "Bearer lapsed")], 401, "Invalid or inactive API token"),
        (&[("Authorization", "Bearer garbled")], 401, "Invalid or inactive API token"),
        (&[("Authorization", "Bearer leased")], 200, ""),
        (&[("Authorization", "Bearer read")], 200, ""),
        (&[("authorization", "Bearer write")], 200, ""),
        // An unscoped row grants nothing (operator ruling 2026-12-11 R1(1)), as TokenRepository::permits.
        (&[("Authorization", "Bearer null")], 403, "Token scope does not permit GET on the ops plane"),
        (&[("Authorization", "Bearer blank")], 403, "Token scope does not permit GET on the ops plane"),
        (&[("Authorization", "Bearer halt")], 403, "Token scope does not permit GET on the ops plane"),
        (&[("Authorization", "Bearer answer")], 403, "the wing-answer token reaches the inbox answer and nothing else"),
        (&[("Authorization", "Bearer bff")], 401, "face-bff request without a canonical X-Nos-User-Uid"),
        (&[("Authorization", "Bearer bff"), ("X-Nos-User-Uid", "a--b")], 401, "face-bff request without a canonical X-Nos-User-Uid"),
        (&[("Authorization", "Bearer bff"), ("X-Nos-User-Uid", "alice"), ("X-Nos-User-Groups", "nos-users")], 403, t1),
        (&[("Authorization", "Bearer bff"), ("X-Nos-User-Uid", "alice"), ("X-Nos-User-Groups", "a NOS-PROVIDERS")], 200, ""),
        (&[("Authorization", "Bearer thal")], 401, "thalamus request without a canonical X-Nos-User-Uid"),
        (&[("Authorization", "Bearer thal"), ("X-Nos-User-Uid", "alice"), ("X-Nos-User-Groups", "nos-admins")], 403, thal),
    ];
    for path in ["/api/v1/pulse_jobs", "/api/v1/pulse_runs", "/api/v1/pulse_runs/summary", "/api/v1/pulse_runs/r1"] {
        for (headers, code, error) in cases {
            let (got, body) = get(s.1, path, headers);
            assert_eq!(got, *code, "{path} {headers:?}: {body}");
            assert!(!body.contains(SECRET), "{path} {headers:?} leaked an env value: {body}");
            if !error.is_empty() {
                let v: serde_json::Value = serde_json::from_str(&body).unwrap();
                assert_eq!(v, serde_json::json!({"error": error, "code": code}), "{path} {headers:?}");
            }
        }
    }
    let (_, body) = get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer read")]);
    let v: serde_json::Value = serde_json::from_str(&body).unwrap();
    assert_eq!(v["jobs"]["p:a"]["env_keys"], serde_json::json!(["WING_API_TOKEN", "PLAIN"]), "{body}");
    assert!(v["jobs"]["p:a"].get("env_json").is_none(), "{body}");
    assert_eq!(get(s.1, "/api/v1/pulse_runs/nope", &[("Authorization", "Bearer read")]).0, 404);
}

#[test]
fn what_stays_phps_is_not_answered_here() {
    let (s, _db) = serve("php");
    // /due hands the daemon env VALUES (PHP's leak, reported, not ported); a window is strtotime()'s.
    for path in ["/api/v1/pulse_jobs/due", "/api/v1/pulse_jobs/p:a", "/api/v1/pulse_runs?since=yesterday", "/api/v1/pulse_runs/r1/finish"] {
        let (code, body) = get(s.1, path, &[("Authorization", "Bearer read")]);
        assert_eq!((code, body.as_str()), (404, "not found\n"), "{path}");
    }
}

// ── B2: a Txn-Token bound to the door's bearer (EndUser::fromToken; tests/anatomy/test_wing_delegation_token.py) ──

const FIXTURE: &str = include_str!("../../../contracts/fixtures/delegation/delegation.fixture.json");

fn b64(b: &[u8]) -> String {
    const A: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    b.chunks(3).flat_map(|c| {
        let n = c.iter().enumerate().fold(0u32, |n, (i, b)| n | u32::from(*b) << (16 - 8 * i));
        (0..=c.len()).map(move |i| A[(n >> (18 - 6 * i) & 63) as usize] as char)
    }).collect()
}

/// A token as Bone mints it, signed with sha256(seed) (the fixture's FAKE leaf, or another), with `edit` applied.
fn txn(seed: &str, edit: impl FnOnce(&mut serde_json::Value, &mut serde_json::Value)) -> String {
    let fx: serde_json::Value = serde_json::from_str(FIXTURE).unwrap();
    let s = format!("spiffe://{}", fx["trust_domain"].as_str().unwrap());
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs();
    let mut head = serde_json::json!({"alg": "EdDSA", "kid": fx["jwks"]["keys"][0]["kid"], "typ": "txntoken+jwt"});
    let mut claims = serde_json::json!({
        "iss": format!("{s}/organ/bone"), "aud": format!("{s}/organ/wing"), "sub": "alice",
        "act": {"sub": format!("{s}/door/face-bff")}, "tctx": {"groups": ["nos-admins"]}, "scope": "wing.read",
        "txn": "FAKE-txn-0001", "iat": now, "exp": now + 300, "jti": "00000000-0000-4000-8000-000000000001", "nos_deleg": 1,
    });
    edit(&mut head, &mut claims);
    let signing = format!("{}.{}", b64(head.to_string().as_bytes()), b64(claims.to_string().as_bytes()));
    let key = ring::signature::Ed25519KeyPair::from_seed_unchecked(ring::digest::digest(&ring::digest::SHA256, seed.as_bytes()).as_ref()).unwrap();
    format!("{signing}.{}", b64(key.sign(signing.as_bytes()).as_ref()))
}

#[test]
fn a_txn_token_bound_to_its_door_is_the_person() {
    use ring::signature::KeyPair;
    let fx: serde_json::Value = serde_json::from_str(FIXTURE).unwrap();
    let leaf = fx["seed_leaf"].as_str().unwrap();
    let td = fx["trust_domain"].as_str().unwrap();
    let pair = ring::signature::Ed25519KeyPair::from_seed_unchecked(ring::digest::digest(&ring::digest::SHA256, leaf.as_bytes()).as_ref()).unwrap();
    assert_eq!(b64(pair.public_key().as_ref()), fx["jwks"]["keys"][0]["x"], "the test key is the contract's");
    let jwks = fx["jwks"].to_string();
    let env = [("NOS_DELEGATION_JWKS", jwks.as_str()), ("NOS_TRUST_DOMAIN", td)];
    let (s, db) = serve_with("txn", &env);
    token(&db, "bff", "face-bff", Some("wing.operator,wing.write"), 1);
    token(&db, "thal", "thalamus", Some("wing.write"), 1);
    let ok = txn(leaf, |_, _| {});
    let door = |d: &'static str| move |_: &mut serde_json::Value, c: &mut serde_json::Value| c["act"]["sub"] = format!("spiffe://{td}/door/{d}").into();
    let refused = "face-bff request with a refused Txn-Token";
    let thal = "the thalamus token speaks for a person only to start or stop an agent session and read it";
    let cases = vec![
        ("RED on the base: a valid token, no X-Nos-User", vec![("Txn-Token", ok.clone())], 200, ""),
        ("tctx.groups below Tier 1, forged headers beside it", vec![
            ("Txn-Token", txn(leaf, |_, c| c["tctx"]["groups"] = serde_json::json!(["nos-users"]))),
            ("X-Nos-User-Uid", "bob".into()), ("X-Nos-User-Groups", "nos-admins".into())], 403,
            "This estate-wide read is Tier 1 (nos-providers or nos-admins) only"),
        ("the thalamus door on the face-bff bearer", vec![("Txn-Token", txn(leaf, door("thalamus")))], 401, refused),
        ("keap audience", vec![("Txn-Token", txn(leaf, |_, c| c["aud"] = format!("spiffe://{td}/organ/keap").into()))], 401, refused),
        ("expired", vec![("Txn-Token", txn(leaf, |_, c| {
            c["iat"] = (c["iat"].as_u64().unwrap() - 400).into();
            c["exp"] = (c["exp"].as_u64().unwrap() - 400).into();
        }))], 401, refused),
        ("lives longer than 300 s", vec![("Txn-Token", txn(leaf, |_, c| c["exp"] = (c["exp"].as_u64().unwrap() + 1).into()))], 401, refused),
        ("signed by another key", vec![("Txn-Token", txn("FAKE-not-bone", |_, _| {}))], 401, refused),
        ("unknown kid", vec![("Txn-Token", txn(leaf, |h, _| h["kid"] = "61fec0e3ae1c6f95".into()))], 401, refused),
        ("alg none", vec![("Txn-Token", txn(leaf, |h, _| h["alg"] = "none".into()))], 401, refused),
        ("another issuer", vec![("Txn-Token", txn(leaf, |_, c| c["iss"] = format!("spiffe://{td}/organ/wing").into()))], 401, refused),
        ("non-canonical sub", vec![("Txn-Token", txn(leaf, |_, c| c["sub"] = "Alice".into()))], 401, refused),
        ("bad signature beside good headers", vec![("Txn-Token", format!("{}AAAA", &ok[..ok.len() - 4])),
            ("X-Nos-User-Uid", "alice".into()), ("X-Nos-User-Groups", "nos-admins".into())], 401, refused),
        ("legacy headers alone, not required", vec![("X-Nos-User-Uid", "alice".into()), ("X-Nos-User-Groups", "nos-admins".into())], 200, ""),
    ];
    for (why, extra, code, error) in &cases {
        let mut headers = vec![("Authorization", "Bearer bff".to_owned())];
        headers.extend(extra.iter().cloned());
        let h: Vec<(&str, &str)> = headers.iter().map(|(k, v)| (*k, v.as_str())).collect();
        let (got, body) = get(s.1, "/api/v1/pulse_jobs", &h);
        assert_eq!(got, *code, "{why}: {body}");
        if !error.is_empty() {
            assert_eq!(serde_json::from_str::<serde_json::Value>(&body).unwrap(), serde_json::json!({"error": error, "code": code}), "{why}");
        }
    }
    let thal_door = txn(leaf, door("thalamus"));
    let (got, body) = get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer thal"), ("Txn-Token", &thal_door)]);
    assert_eq!((got, serde_json::from_str::<serde_json::Value>(&body).unwrap()["error"].as_str()), (403, Some(thal)), "{body}");
    let (got, body) = get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer thal"), ("Txn-Token", &ok)]);
    assert_eq!(got, 401, "the face-bff door on the thalamus bearer: {body}");
    drop(s);

    let (s, db) = serve_with("txn-required", &[env[0], env[1], ("WING_DELEGATION_REQUIRED", "1")]);
    token(&db, "bff", "face-bff", Some("wing.operator,wing.write"), 1);
    let (got, body) = get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer bff"), ("X-Nos-User-Uid", "alice"), ("X-Nos-User-Groups", "nos-admins")]);
    assert_eq!((got, body.contains("face-bff request without a Txn-Token")), (401, true), "required ends the headers: {body}");
    assert_eq!(get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer bff"), ("Txn-Token", &ok)]).0, 200);
    drop(s);

    let (s, db) = serve_with("txn-nokey", &[]);
    token(&db, "bff", "face-bff", Some("wing.operator,wing.write"), 1);
    assert_eq!(get(s.1, "/api/v1/pulse_jobs", &[("Authorization", "Bearer bff"), ("Txn-Token", &ok)]).0, 401, "no key rendered: no token holds");
}
