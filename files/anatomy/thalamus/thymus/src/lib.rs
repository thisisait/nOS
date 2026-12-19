//! Thymus: the immune organ that decides who may do what (name ruled 2026-12-18, roadmap row thymus).
//! Pure and total: no IO, env, clock or fs. The caller hands in the policy, which is
//! state/genome/permissions.yml read as data; `vectors.tsv` beside this crate is the shared truth table.
#![forbid(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};

/// The tiers a person can hold: 1 is the operator, 4 a guest. Access is cumulative, lowest wins.
pub const TIERS: std::ops::RangeInclusive<u8> = 1..=4;

/// The one group normalisation. Exact match is what the thalamus did before this crate; ruling R2
/// decides whether `NOS-Admins` is tier 1 too (vectors.tsv row 60). Change it here, nowhere else.
fn normalise(group: &str) -> &str {
    group
}

/// Group → its own tier (config.d/35-identity.yml `authentik_rbac_tiers`, the genome's `tiers:`).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Tiers(BTreeMap<String, u8>);

impl Tiers {
    /// (tier, its groups). A cumulative list is fine: a group listed under two tiers keeps the lowest.
    /// A tier outside 1..=4 is refused, never clamped.
    pub fn new<G, L>(lists: impl IntoIterator<Item = (u8, L)>) -> Result<Tiers, String>
    where
        G: AsRef<str>,
        L: IntoIterator<Item = G>,
    {
        let mut map = BTreeMap::new();
        for (tier, groups) in lists {
            if !TIERS.contains(&tier) {
                return Err(format!("tier {tier} is not one of 1..=4"));
            }
            for g in groups {
                let t = map.entry(normalise(g.as_ref()).to_string()).or_insert(tier);
                *t = (*t).min(tier);
            }
        }
        Ok(Tiers(map))
    }

    pub fn groups(&self) -> impl Iterator<Item = (&str, u8)> {
        self.0.iter().map(|(g, t)| (g.as_str(), *t))
    }
}

/// The best (lowest) tier the groups hold; None when no group is a tier group.
pub fn tier_of(tiers: &Tiers, groups: &[String]) -> Option<u8> {
    groups.iter().filter_map(|g| tiers.0.get(normalise(g))).copied().min()
}

/// Who asks. A person's rights come from their groups; every other principal is a genome role.
/// An Authentik superuser is a `User` like any other: the flag grants nothing here (ruling R4).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Principal {
    User(String),
    Agent(String),
    Door(String),
    Engine(String),
    OperatorLocal,
    Anonymous,
}

impl Principal {
    /// The genome role string (`agent:x`, `door:y`, `engine:z`, `operator-local`); None for a person.
    fn role(&self) -> Option<String> {
        match self {
            Principal::Agent(n) => Some(format!("agent:{n}")),
            Principal::Door(n) => Some(format!("door:{n}")),
            Principal::Engine(n) => Some(format!("engine:{n}")),
            Principal::OperatorLocal => Some("operator-local".into()),
            Principal::User(_) | Principal::Anonymous => None,
        }
    }
}

/// How the adapter learned who the subject is. The core trusts nothing else.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Channel {
    /// X-Authentik-* headers; believed only when the edge token or proxy secret was checked.
    Edge { token_verified: bool },
    /// A bearer token. None or an empty list is NULL: it opens nothing.
    Bearer { scopes: Option<Vec<String>> },
    /// The kernel named the peer: a unix socket (identity map) or a loopback identity.
    Local,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Subject {
    pub principal: Principal,
    /// Raw groups as the door reported them; the core normalises them.
    pub groups: Vec<String>,
    pub channel: Channel,
}

/// Closed: Rust, TS, PHP and any proof agree on WHY.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reason {
    UnknownCapability,
    UntrustedChannel,
    Unauthenticated,
    Unscoped,
    OutOfScope,
    NoKnownGroup,
    TierTooLow,
    NotAHolder,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Allow,
    /// Allowed after an approval card (the thalamus runs it).
    Ask,
    Deny(Reason),
}

/// Who holds one capability.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Holders {
    /// The highest tier number that passes; tiers 1..=max_tier all do. None: no person holds it.
    pub max_tier: Option<u8>,
    /// Non-person roles: `agent:x`, `door:y`, `engine:z`, `operator-local`.
    pub roles: BTreeSet<String>,
}

/// The policy as data: state/genome/permissions.yml, read by the caller.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Genome {
    pub tiers: Tiers,
    pub caps: BTreeMap<String, Holders>,
    /// Capabilities a holder exercises only after an approval card. The genome marks none today.
    pub approvals: BTreeSet<String>,
}

impl Genome {
    /// `caps` maps a capability to its holder strings as the genome writes them (`tier:2`, `agent:x`).
    /// Refused: a tier outside 1..=4, tier holders that are not 1..=k (a lower tier always holds what
    /// a higher one does), an empty holder, and an approval on an unknown capability.
    pub fn new<C, H>(tiers: Tiers, caps: impl IntoIterator<Item = (C, Vec<H>)>, approvals: impl IntoIterator<Item = C>) -> Result<Genome, String>
    where
        C: Into<String>,
        H: AsRef<str>,
    {
        let mut out = BTreeMap::new();
        for (cap, holders) in caps {
            let cap = cap.into();
            let mut h = Holders::default();
            let mut seen = BTreeSet::new();
            for holder in &holders {
                let holder = holder.as_ref();
                match holder.strip_prefix("tier:") {
                    Some(n) => match n.parse::<u8>() {
                        Ok(t) if TIERS.contains(&t) => {
                            seen.insert(t);
                        }
                        _ => return Err(format!("{cap}: {holder} is not tier:1..=4")),
                    },
                    None if holder.is_empty() => return Err(format!("{cap}: an empty holder")),
                    None => {
                        h.roles.insert(holder.to_string());
                    }
                }
            }
            h.max_tier = seen.last().copied();
            if let Some(max) = h.max_tier {
                if seen.len() != usize::from(max) {
                    return Err(format!("{cap}: tiers {seen:?} skip one; a lower tier holds what a higher one does"));
                }
            }
            out.insert(cap, h);
        }
        let mut marked = BTreeSet::new();
        for a in approvals {
            let a = a.into();
            if !out.contains_key(&a) {
                return Err(format!("approval on {a}, which is no capability"));
            }
            marked.insert(a);
        }
        Ok(Genome { tiers, caps: out, approvals: marked })
    }
}

/// May `s` exercise `cap`? The first failing step answers; every step fails closed.
pub fn decide(g: &Genome, s: &Subject, cap: &str) -> Decision {
    let Some(h) = g.caps.get(cap) else {
        return Decision::Deny(Reason::UnknownCapability);
    };
    match &s.channel {
        Channel::Edge { token_verified: false } => return Decision::Deny(Reason::UntrustedChannel),
        Channel::Bearer { scopes } => match scopes.as_deref() {
            None | Some([]) => return Decision::Deny(Reason::Unscoped),
            Some(held) if !held.iter().any(|x| x == cap) => return Decision::Deny(Reason::OutOfScope),
            Some(_) => {}
        },
        Channel::Edge { token_verified: true } | Channel::Local => {}
    }
    let refused = match &s.principal {
        Principal::Anonymous => Some(Reason::Unauthenticated),
        Principal::User(_) => match (tier_of(&g.tiers, &s.groups), h.max_tier) {
            (None, _) => Some(Reason::NoKnownGroup),
            (Some(_), None) => Some(Reason::NotAHolder),
            (Some(t), Some(max)) if t > max => Some(Reason::TierTooLow),
            (Some(_), Some(_)) => None,
        },
        p => match p.role() {
            Some(r) if h.roles.contains(&r) => None,
            _ => Some(Reason::NotAHolder),
        },
    };
    match refused {
        Some(why) => Decision::Deny(why),
        None if g.approvals.contains(cap) => Decision::Ask,
        None => Decision::Allow,
    }
}
