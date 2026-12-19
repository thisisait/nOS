//! The Thymus over the real genome: vectors.tsv, the whole finite domain, and the thalamus's old tier checks.
use serde_yaml_ng::Value;
use std::path::PathBuf;
use thymus::{decide, tier_of, Channel, Decision, Genome, Principal, Reason, Subject, Tiers};

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../..")
}

fn yaml(rel: &str) -> Value {
    let text = std::fs::read_to_string(repo().join(rel)).expect(rel);
    serde_yaml_ng::from_str(&text).expect(rel)
}

fn strings(v: &Value) -> Vec<String> {
    v.as_sequence().expect("a list").iter().map(|s| s.as_str().expect("a string").to_string()).collect()
}

/// authentik_rbac_tiers: the cumulative lists the thalamus env is rendered from.
fn identity_lists() -> Vec<(u8, Vec<String>)> {
    let cfg = yaml("config.d/35-identity.yml");
    cfg["authentik_rbac_tiers"].as_sequence().expect("authentik_rbac_tiers").iter()
        .map(|t| (t["tier"].as_u64().expect("tier") as u8, strings(&t["groups"])))
        .collect()
}

fn genome() -> Genome {
    let g = yaml("state/genome/permissions.yml");
    let own: Vec<(u8, Vec<String>)> = g["tiers"].as_mapping().expect("tiers").iter()
        .map(|(k, v)| (k.as_u64().expect("tier") as u8, strings(v)))
        .collect();
    let tiers = Tiers::new(own).expect("genome tiers");
    // Group names come from config.d/35-identity.yml; the genome's own groups must say the same.
    assert_eq!(tiers, Tiers::new(identity_lists()).expect("identity tiers"), "genome tiers ≠ authentik_rbac_tiers");
    let caps: Vec<(String, Vec<String>)> = g["capabilities"].as_mapping().expect("capabilities").iter()
        .map(|(k, v)| (k.as_str().expect("cap").to_string(), strings(v)))
        .collect();
    let approvals = g.get("approvals").map(strings).unwrap_or_default();
    Genome::new(tiers, caps, approvals).expect("the genome parses")
}

fn user(groups: &[String], channel: Channel) -> Subject {
    Subject { principal: Principal::User("p".into()), groups: groups.to_vec(), channel }
}

fn subsets(universe: &[String]) -> impl Iterator<Item = Vec<String>> + '_ {
    (0u32..1 << universe.len()).map(move |m| universe.iter().enumerate().filter(|(i, _)| m & (1 << i) != 0).map(|(_, g)| g.clone()).collect())
}

fn principal(s: &str) -> Principal {
    match s.split_once(':') {
        Some(("user", n)) => Principal::User(n.into()),
        Some(("agent", n)) => Principal::Agent(n.into()),
        Some(("door", n)) => Principal::Door(n.into()),
        Some(("engine", n)) => Principal::Engine(n.into()),
        None if s == "operator-local" => Principal::OperatorLocal,
        None if s == "anon" => Principal::Anonymous,
        _ => panic!("subject {s}"),
    }
}

fn channel(s: &str) -> Channel {
    match s {
        "local" => Channel::Local,
        "edge" => Channel::Edge { token_verified: true },
        "edge-unverified" => Channel::Edge { token_verified: false },
        "bearer:null" => Channel::Bearer { scopes: None },
        _ => match s.strip_prefix("bearer:") {
            Some("") => Channel::Bearer { scopes: Some(vec![]) },
            Some(sc) => Channel::Bearer { scopes: Some(sc.split('+').map(str::to_string).collect()) },
            None => panic!("channel {s}"),
        },
    }
}

#[test]
fn vectors_tsv_holds() {
    let g = genome();
    let text = std::fs::read_to_string(repo().join("files/anatomy/thalamus/thymus/vectors.tsv")).expect("vectors.tsv");
    let rows: Vec<Vec<&str>> = text.lines().filter(|l| !l.starts_with('#') && !l.is_empty()).skip(1).map(|l| l.split('\t').collect()).collect();
    let (mut ran, mut failed) = (0, vec![]);
    for r in &rows {
        assert_eq!(r.len(), 9, "row {r:?}");
        let (id, groups, cap, expected, reason) = (r[0], r[2], r[5], r[6], r[7]);
        if expected == "ruling" {
            continue;
        }
        let groups: Vec<String> = if groups == "-" { vec![] } else { groups.split(',').map(str::to_string).collect() };
        let got = decide(&g, &Subject { principal: principal(r[1]), groups, channel: channel(r[3]) }, cap);
        let want = match (expected, reason) {
            ("allow", "-") => Decision::Allow,
            ("ask", "-") => Decision::Ask,
            ("deny", why) => Decision::Deny(match why {
                "UnknownCapability" => Reason::UnknownCapability,
                "UntrustedChannel" => Reason::UntrustedChannel,
                "Unauthenticated" => Reason::Unauthenticated,
                "Unscoped" => Reason::Unscoped,
                "OutOfScope" => Reason::OutOfScope,
                "NoKnownGroup" => Reason::NoKnownGroup,
                "TierTooLow" => Reason::TierTooLow,
                "NotAHolder" => Reason::NotAHolder,
                other => panic!("row {id}: reason {other}"),
            }),
            other => panic!("row {id}: expected {other:?}"),
        };
        ran += 1;
        if got != want {
            failed.push(format!("row {id}: {cap} want {want:?} got {got:?}"));
        }
    }
    assert!(failed.is_empty(), "{failed:#?}");
    assert!(ran >= 40, "only {ran} of {} rows ran", rows.len());
    eprintln!("vectors.tsv: {ran} of {} rows ran", rows.len());
}

#[test]
fn the_whole_finite_domain_keeps_the_invariants() {
    let g = genome();
    let universe: Vec<String> = g.tiers.groups().map(|(n, _)| n.to_string()).collect();
    assert!(!g.caps.is_empty() && !universe.is_empty());
    let all: Vec<Vec<String>> = subsets(&universe).collect();
    assert_eq!(all.len(), 1 << universe.len());
    let mut checked = 0;
    for (cap, h) in &g.caps {
        for set in &all {
            let d = decide(&g, &user(set, Channel::Local), cap);
            checked += 1;
            // The channel a person came by changes nothing once it is trusted; untrusted or unscoped is nothing.
            assert_eq!(d, decide(&g, &user(set, Channel::Edge { token_verified: true }), cap));
            assert_eq!(decide(&g, &user(set, Channel::Edge { token_verified: false }), cap), Decision::Deny(Reason::UntrustedChannel));
            for scopes in [None, Some(vec![])] {
                assert_eq!(decide(&g, &user(set, Channel::Bearer { scopes }), cap), Decision::Deny(Reason::Unscoped), "{cap} {set:?}");
            }
            if set.is_empty() {
                assert_eq!(d, Decision::Deny(Reason::NoKnownGroup), "{cap}: no group must deny");
            }
            // Lower tier ⊇ higher tier: allowed exactly when the best tier is within the holders' range.
            let best = tier_of(&g.tiers, set);
            let held = matches!((best, h.max_tier), (Some(t), Some(m)) if t <= m);
            assert_eq!(!matches!(d, Decision::Deny(_)), held, "{cap} {set:?}");
            // Ask only where the genome marks an approval.
            if d == Decision::Ask {
                assert!(g.approvals.contains(cap), "{cap}: Ask without an approval mark");
            }
            // Monotone: one more group never turns an allow into a deny.
            if !matches!(d, Decision::Deny(_)) {
                for extra in &universe {
                    let mut more = set.clone();
                    more.push(extra.clone());
                    assert!(!matches!(decide(&g, &user(&more, Channel::Local), cap), Decision::Deny(_)), "{cap} {set:?} + {extra}");
                }
            }
        }
        // Every non-person role: allowed exactly when the genome names it.
        for role in g.caps.values().flat_map(|h| h.roles.iter()) {
            let p = match role.split_once(':') {
                Some(("agent", n)) => Principal::Agent(n.into()),
                Some(("door", n)) => Principal::Door(n.into()),
                Some(("engine", n)) => Principal::Engine(n.into()),
                _ if role == "operator-local" => Principal::OperatorLocal,
                _ => panic!("role {role}"),
            };
            let s = |channel| Subject { principal: p.clone(), groups: vec![], channel };
            let want = if h.roles.contains(role) { Decision::Allow } else { Decision::Deny(Reason::NotAHolder) };
            assert_eq!(decide(&g, &s(Channel::Local), cap), want, "{role} {cap}");
            assert_eq!(decide(&g, &s(Channel::Bearer { scopes: Some(vec![cap.clone()]) }), cap), want, "{role} {cap}");
            assert_eq!(decide(&g, &s(Channel::Bearer { scopes: None }), cap), Decision::Deny(Reason::Unscoped));
        }
    }
    assert!(g.approvals.is_empty(), "the genome now marks approvals: add vectors for them");
    let op = user(&universe, Channel::Local);
    assert_eq!(decide(&g, &op, "no.such.capability"), Decision::Deny(Reason::UnknownCapability));
    eprintln!("finite domain: {} caps x {} group subsets = {checked}", g.caps.len(), all.len());
}

#[test]
fn ask_appears_only_where_an_approval_is_marked() {
    let tiers = Tiers::new([(1, ["a"]), (2, ["m"])]).expect("tiers");
    let g = Genome::new(tiers, [("x", vec!["tier:1", "tier:2"]), ("y", vec!["tier:1", "tier:2"])], ["x"]).expect("genome");
    for (groups, x, y) in [(vec!["a"], Decision::Ask, Decision::Allow), (vec!["m"], Decision::Ask, Decision::Allow), (vec![], Decision::Deny(Reason::NoKnownGroup), Decision::Deny(Reason::NoKnownGroup))] {
        let s = user(&groups.iter().map(|g| g.to_string()).collect::<Vec<_>>(), Channel::Local);
        assert_eq!((decide(&g, &s, "x"), decide(&g, &s, "y")), (x, y), "{groups:?}");
    }
}

#[test]
fn a_malformed_genome_is_refused_not_guessed() {
    let t = || Tiers::new([(1, ["a"])]).expect("tiers");
    assert!(Tiers::new([(0, ["a"])]).is_err() && Tiers::new([(5, ["a"])]).is_err());
    assert!(Genome::new(t(), [("c", vec!["tier:2"])], Vec::<&str>::new()).is_err(), "tier 2 without tier 1");
    assert!(Genome::new(t(), [("c", vec!["tier:9"])], Vec::<&str>::new()).is_err());
    assert!(Genome::new(t(), [("c", vec!["tier:x"])], Vec::<&str>::new()).is_err());
    assert!(Genome::new(t(), [("c", vec![""])], Vec::<&str>::new()).is_err());
    assert!(Genome::new(t(), [("c", vec!["tier:1"])], ["d"]).is_err(), "approval on an unknown cap");
}

/// The thalamus's is_tier1/is_tier2 before this crate, kept here as the reference the swap must equal.
#[test]
fn tier_of_equals_the_old_thalamus_checks() {
    let lists = identity_lists();
    let list = |n: u8| lists.iter().find(|(t, _)| *t == n).map(|(_, g)| g.clone()).expect("tier list");
    let mut universe: Vec<String> = list(4);
    universe.extend(["NOS-Admins", " nos-admins", "", "nos-maintainers", "authentik Admins"].map(String::from));
    for (t1, t2) in [(list(1), list(2)), (vec!["nos-admins".into()], vec!["nos-admins".into(), "nos-managers".into()]), (vec![], vec![])] {
        let old1 = |gs: &[String]| gs.iter().any(|g| t1.contains(g));
        let old2 = |gs: &[String]| old1(gs) || gs.iter().any(|g| t2.contains(g));
        let tiers = Tiers::new([(1, &t1), (2, &t2)]).expect("tiers");
        for set in subsets(&universe) {
            let best = tier_of(&tiers, &set);
            assert_eq!(best == Some(1), old1(&set), "tier 1 {set:?}");
            assert_eq!(best.is_some_and(|t| t <= 2), old2(&set), "tier 2 {set:?}");
        }
    }
}
