// REQ-2404: the token check's interface (docs/arch/compiled-operations.md, "Token check").
//
// What a credential proves (`Claims`) is separate from what its holder may do (`Principal`): the
// first is a function of the token, the rules and the clock; the second is the control plane's and
// is resolved by Python. Nothing here reads a database, takes the GIL or logs a credential.

use std::borrow::Cow;
use std::fmt;
use std::sync::Arc;

#[cfg(feature = "python")]
pub mod python;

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
}

/// One verification key. `Debug` never shows the material.
#[derive(Clone)]
pub struct Key {
    /// The JWKS `kid`; None for a deployment's own signing secret, which has none.
    pub kid: Option<Box<str>>,
    pub algorithm: Algorithm,
    /// HS256: the secret's bytes. RS256: the public key, DER SubjectPublicKeyInfo.
    pub material: Arc<[u8]>,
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
    pub keys: Vec<Key>,
    /// When the keys must be read again from the JWKS endpoint; None for a key that does not age.
    /// Past it the check answers `Undecided::KeysStale`, never a verdict from the old keys.
    pub keys_valid_until: Option<UnixSeconds>,
    /// `aud` must hold one of these; None when the provider checks no audience.
    pub audience: Option<Vec<Box<str>>>,
    pub issuer: Option<Box<str>>,
    /// Claims a token without which is refused, in the order they are checked.
    pub required: Vec<Box<str>>,
    pub leeway_s: u32,
}

/// The PyJWT exception a refusal is raised as: every one `jwt.decode` raises for the options
/// Provisa's providers pass.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum RefusalClass {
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
}

impl Refusal {
    pub fn expired() -> Self {
        Self {
            class: RefusalClass::ExpiredSignatureError,
            text: "Signature has expired".into(),
        }
    }

    pub fn bad_signature() -> Self {
        Self {
            class: RefusalClass::InvalidSignatureError,
            text: "Signature verification failed".into(),
        }
    }

    pub fn algorithm_not_allowed() -> Self {
        Self {
            class: RefusalClass::InvalidAlgorithmError,
            text: "The specified alg value is not allowed".into(),
        }
    }

    pub fn missing(claim: &str) -> Self {
        Self {
            class: RefusalClass::MissingRequiredClaimError,
            text: format!("Token is missing the \"{claim}\" claim").into(),
        }
    }
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.text)
    }
}

/// Why the check gives no verdict here: Python must act first. Never a refusal, never an accept.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Undecided {
    /// The keys' lifetime ended, or the token names a `kid` the snapshot does not hold: the JWKS
    /// is read again (Python does the HTTP call) and a new snapshot published.
    KeysStale,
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
    /// `Rules::generation`: the provider's configuration and keys.
    pub rules: u64,
    /// The control plane's version of role grants, memberships, accounts and access tokens.
    pub grants: u64,
    /// The model version, whose role definitions say what each role id may do.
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

    const STAMP: AccessStamp = AccessStamp {
        rules: 1,
        grants: 2,
        model: 3,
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
        for moved in [
            AccessStamp { rules: 9, ..STAMP },
            AccessStamp { grants: 9, ..STAMP },
            AccessStamp { model: 9, ..STAMP },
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
            material: Arc::from(&b"abc"[..]),
        };
        let shown = format!("{key:?}");
        assert!(shown.contains("<hidden>") && !shown.contains("97"), "{shown}");
    }
}
