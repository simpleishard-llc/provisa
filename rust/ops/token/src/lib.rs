// REQ-2404: the token check's interface (docs/arch/compiled-operations.md, "Token check").
//
// What a credential proves (`Claims`) is separate from what its holder may do (`Principal`): the
// first is a function of the token, the rules and the clock; the second is the control plane's and
// is resolved by Python and kept here (`Principals`) for as long as the control plane says nothing
// it rests on has moved. Nothing here takes the GIL or logs a credential.

use std::borrow::Cow;
use std::fmt;
use std::sync::Arc;

mod check;
mod json;
mod principals;
#[cfg(feature = "python")]
pub mod python;
mod watch;

pub use check::Checker;
pub use principals::{Candidate, Key as PrincipalKey, Planes, Principals, Reading};
pub use watch::{Moment, Watch, BOUND};

/// Seconds since the Unix epoch, as a JWT's `exp`, `nbf` and `iat` count them.
pub type UnixSeconds = i64;

/// The signature algorithms Provisa accepts. `none` is not one: a token naming it is refused.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Algorithm {
    /// Provisa's own sessions: simple, basic, ldap, saml, superuser and break-glass.
    Hs256,
    /// An identity provider's tokens: keycloak and oauth, keys from its JWKS.
    Rs256,
}

impl Algorithm {
    /// The algorithm a token header's `alg` names; None for every name not accepted.
    pub fn named(name: &str) -> Option<Self> {
        match name {
            "HS256" => Some(Self::Hs256),
            "RS256" => Some(Self::Rs256),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Hs256 => "HS256",
            Self::Rs256 => "RS256",
        }
    }
}

/// One verification key. `Debug` never shows the material.
#[derive(Clone)]
pub struct Key {
    /// The JWKS `kid`; None for a deployment's own signing secret, which has none.
    pub kid: Option<Box<str>>,
    pub algorithm: Algorithm,
    /// HS256: the secret's bytes. RS256: the public key, DER RSAPublicKey (PKCS #1), 1024 to 8192
    /// bits. Err is the text PyJWT refuses every token of this key with: a secret that is a public
    /// key, a JWKS entry that is no RSA key.
    pub material: Result<Arc<[u8]>, Box<str>>,
}

impl fmt::Debug for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "Key {{ kid: {:?}, algorithm: {:?}, material: <hidden> }}",
            self.kid, self.algorithm
        )
    }
}

/// How one provider's tokens are checked: an immutable snapshot Python publishes. A changed
/// provider setting or a rotated key is a new snapshot with a higher `generation`.
#[derive(Clone, Debug)]
pub struct Rules {
    pub generation: u64,
    /// A deployment's one secret, or the keys of an identity provider's JWKS, the first of a kid.
    pub keys: Vec<Key>,
    /// When the keys must be read again from the JWKS endpoint; None for a key that does not age.
    /// Past it the check answers `Undecided::KeysStale`, never a verdict from the old keys. A JWKS
    /// not read yet is no keys, valid until an instant already past.
    pub keys_valid_until: Option<UnixSeconds>,
    /// `aud` must hold one of these; None when the provider checks no audience.
    pub audience: Option<Vec<Box<str>>>,
    pub issuer: Option<Box<str>>,
    /// Claims a token without which is refused, in the order they are checked.
    pub required: Vec<Box<str>>,
    pub leeway_s: u32,
}

impl Rules {
    /// Whether the keys are an identity provider's: RS256, found by `kid`, read again as they age.
    /// Otherwise they are the deployment's own HS256 secret.
    pub fn reads_jwks(&self) -> bool {
        self.keys_valid_until.is_some()
    }
}

/// The PyJWT exception a refusal is raised as: every one `jwt.decode` raises for the options
/// Provisa's providers pass.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum RefusalClass {
    InvalidTokenError,
    InvalidKeyError,
    DecodeError,
    InvalidAlgorithmError,
    InvalidSignatureError,
    ExpiredSignatureError,
    ImmatureSignatureError,
    InvalidIssuedAtError,
    InvalidAudienceError,
    InvalidIssuerError,
    InvalidSubjectError,
    InvalidJTIError,
    MissingRequiredClaimError,
}

/// Why a token is refused: the class and the text PyJWT raises for it, which the Python callers
/// catch and log today. The text never holds the token or a key.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Refusal {
    pub class: RefusalClass,
    pub text: Cow<'static, str>,
    pub detail: Detail,
}

/// What a caller raising PyJWT's exception needs beside the text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Detail {
    None,
    /// MissingRequiredClaimError is made from the claim's name.
    Claim(Box<str>),
    /// The segment is not JSON. The text ends with what Python's json says is wrong with it, which
    /// differs between Python's versions, so Python adds it.
    NotJson(Segment),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Segment {
    Header,
    Payload,
}

impl Refusal {
    pub fn new(class: RefusalClass, text: impl Into<Cow<'static, str>>) -> Self {
        Self {
            class,
            text: text.into(),
            detail: Detail::None,
        }
    }

    pub fn decode(text: &'static str) -> Self {
        Self::new(RefusalClass::DecodeError, text)
    }

    pub fn expired() -> Self {
        Self::new(RefusalClass::ExpiredSignatureError, "Signature has expired")
    }

    pub fn immature(text: &'static str) -> Self {
        Self::new(RefusalClass::ImmatureSignatureError, text)
    }

    pub fn bad_signature() -> Self {
        Self::new(RefusalClass::InvalidSignatureError, "Signature verification failed")
    }

    pub fn algorithm_not_allowed() -> Self {
        Self::new(
            RefusalClass::InvalidAlgorithmError,
            "The specified alg value is not allowed",
        )
    }

    pub fn missing(claim: &str) -> Self {
        let text = format!("Token is missing the \"{claim}\" claim");
        Self {
            detail: Detail::Claim(claim.into()),
            ..Self::new(RefusalClass::MissingRequiredClaimError, text)
        }
    }
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.text)
    }
}

/// Why the check gives no verdict here: Python must act first. Never a refusal, never an accept.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Undecided {
    /// The keys' lifetime ended, or the token names a `kid` the snapshot does not hold: the JWKS
    /// is read again (Python does the HTTP call) and a new snapshot published. `kid` is the one the
    /// token names, as UTF-8; None when it names none.
    KeysStale { kid: Option<Box<[u8]>> },
    /// Not a JWT this snapshot checks: a personal access token, an HTTP Basic credential, a
    /// Firebase token.
    NotAJwt,
}

/// What a valid token says.
#[derive(Clone, Debug)]
pub struct Claims {
    /// The payload segment, decoded: JSON text, as Python's `json.loads` reads it.
    pub payload: Box<[u8]>,
    pub expires_at: Option<UnixSeconds>,
    /// The `Rules::generation` it was checked under.
    pub generation: u64,
}

/// The result of one check.
#[derive(Clone, Debug)]
pub enum Verdict {
    Valid(Claims),
    Refused(Refusal),
    Undecided(Undecided),
}

/// The one implementation of a token check. `now` is the caller's clock reading, so a test and a
/// replay give it and the check reads no clock of its own.
pub trait TokenCheck: Send + Sync {
    fn check(&self, token: &str, now: UnixSeconds) -> Verdict;
}

/// The roles an unsecured deployment's request names (`X-Provisa-Role`): a comma-separated set in
/// the order given, each trimmed, empty ones dropped, a repeat dropped. An empty set is the
/// deployment's default role, which the caller holds.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RoleHeader(pub Vec<Box<str>>);

impl RoleHeader {
    pub fn parse(header: &str) -> Self {
        let mut names: Vec<Box<str>> = Vec::new();
        for name in header.split(',').map(|name| name.trim_matches(json::is_space)) {
            if !name.is_empty() && !names.iter().any(|held| **held == *name) {
                names.push(name.into());
            }
        }
        Self(names)
    }
}

/// What a caller was resolved to: every field Python's auth middleware binds for a request, made
/// once by Python for a credential and used while `in_force` answers true.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Principal {
    /// The audit record's user.
    pub user_id: Arc<str>,
    /// None on the platform plane: a request acting in no org, whose bytes are not metered.
    pub org_id: Option<Arc<str>>,
    /// The role the kept plan is looked up by: the acting role, or the meta-role of a union.
    pub role_id: Arc<str>,
    /// The session values row filters read (REQ-1877), by name. A list setting is one text value
    /// per element.
    pub session: Arc<[(Box<str>, SessionValue)]>,
    /// The state this was resolved under.
    pub access: AccessStamp,
    /// The earliest of the token's `exp` and the end of any role grant it rests on.
    pub valid_until: Option<UnixSeconds>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SessionValue {
    One(Box<str>),
    Each(Vec<Box<str>>),
}

/// Every version a resolved principal depends on. Any difference ends it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct AccessStamp {
    pub grants: Grants,
    pub serving: Serving,
}

/// The control plane's `access` stamps, each advanced by the write it records, in its transaction
/// (provisa/core/config_stamp.py). Read every second (`Watch`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Grants {
    /// Memberships, accounts, access tokens and the administrator slot.
    pub platform: u64,
    /// The role grants and role definitions of the deployment's own org, where platform rights are
    /// granted.
    pub home: u64,
    /// Those of the org the request acts in.
    pub org: u64,
}

/// What this process serves with, known to it without a read.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Serving {
    /// The authentication configuration's generation.
    pub rules: u64,
    /// The model stamp the org's runtime was loaded at.
    pub model: u64,
}

impl Principal {
    /// Whether this still describes its credential's holder at `now` under `current`.
    pub fn in_force(&self, current: AccessStamp, now: UnixSeconds) -> bool {
        self.access == current && self.valid_until.is_none_or(|end| now < end)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GRANTS: Grants = Grants {
        platform: 1,
        home: 2,
        org: 3,
    };
    const SERVING: Serving = Serving { rules: 4, model: 5 };
    const STAMP: AccessStamp = AccessStamp {
        grants: GRANTS,
        serving: SERVING,
    };

    fn principal(valid_until: Option<UnixSeconds>) -> Principal {
        Principal {
            user_id: "u".into(),
            org_id: None,
            role_id: "analyst".into(),
            session: Arc::new([]),
            access: STAMP,
            valid_until,
        }
    }

    #[test]
    fn a_principal_ends_with_any_version_it_rests_on() {
        assert!(principal(None).in_force(STAMP, 10));
        let grants = |grants| AccessStamp { grants, ..STAMP };
        let serving = |serving| AccessStamp { serving, ..STAMP };
        for moved in [
            grants(Grants { platform: 9, ..GRANTS }),
            grants(Grants { home: 9, ..GRANTS }),
            grants(Grants { org: 9, ..GRANTS }),
            serving(Serving { rules: 9, ..SERVING }),
            serving(Serving { model: 9, ..SERVING }),
        ] {
            assert!(!principal(None).in_force(moved, 10), "{moved:?}");
        }
    }

    #[test]
    fn a_principal_ends_at_its_instant() {
        assert!(principal(Some(11)).in_force(STAMP, 10));
        assert!(!principal(Some(10)).in_force(STAMP, 10));
    }

    #[test]
    fn none_is_not_an_algorithm() {
        for name in ["none", "None", "NONE", "", "hs256", "ES256"] {
            assert_eq!(Algorithm::named(name), None, "{name}");
        }
        assert_eq!(Algorithm::named("HS256"), Some(Algorithm::Hs256));
    }

    #[test]
    fn a_missing_claim_reads_as_pyjwts() {
        assert_eq!(
            Refusal::missing("sub").to_string(),
            "Token is missing the \"sub\" claim"
        );
    }

    #[test]
    fn a_key_is_never_shown() {
        let key = Key {
            kid: None,
            algorithm: Algorithm::Hs256,
            material: Ok(Arc::from(&b"abc"[..])),
        };
        let shown = format!("{key:?}");
        assert!(shown.contains("<hidden>") && !shown.contains("97"), "{shown}");
    }

    #[test]
    fn a_role_header_is_a_set_in_its_order() {
        let names = |header| RoleHeader::parse(header).0.join("|");
        assert_eq!(names(" b , a,,b,\u{1f}a\u{a0}, c d"), "b|a|c d");
        assert_eq!(names(""), "");
        assert_eq!(names(" , "), "");
    }
}
// Proof only: a changed source is rebuilt on a kept build. Reverted in the next commit.
