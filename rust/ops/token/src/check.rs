// The one implementation of the token check: PyJWT 2.15's `decode` for the options Provisa passes,
// with its classes and texts. The steps keep PyJWT's order, so a token wrong in two ways is
// refused for the same one.

use std::borrow::Cow;
use std::sync::Arc;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use ring::{hmac, signature};

use crate::json::{self, Document, Object, Value};
use crate::{Algorithm, Claims, Detail, Key, Refusal, RefusalClass, Rules, Segment, TokenCheck};
use crate::{Undecided, UnixSeconds, Verdict};

type Refusable<T> = Result<T, Refusal>;

/// One `Rules` snapshot, its keys made ready.
pub struct Checker {
    rules: Arc<Rules>,
    keys: Vec<Ready>,
}

enum Ready {
    Hs256(hmac::Key),
    Rs256(signature::UnparsedPublicKey<Arc<[u8]>>),
    Unusable(Box<str>),
}

impl Ready {
    fn new(key: &Key) -> Self {
        match (&key.material, key.algorithm) {
            (Err(why), _) => Self::Unusable(why.clone()),
            (Ok(secret), Algorithm::Hs256) => Self::Hs256(hmac::Key::new(hmac::HMAC_SHA256, secret)),
            (Ok(public), Algorithm::Rs256) => Self::Rs256(signature::UnparsedPublicKey::new(
                // PyJWT takes a key under 2048 bits with a warning, and the caller has given it.
                &signature::RSA_PKCS1_1024_8192_SHA256_FOR_LEGACY_USE_ONLY,
                public.clone(),
            )),
        }
    }

    /// Both compare in constant time where a secret is compared.
    fn verify(&self, signed: &[u8], signature: &[u8]) -> Refusable<()> {
        let verified = match self {
            Self::Hs256(key) => hmac::verify(key, signed, signature),
            Self::Rs256(key) => key.verify(signed, signature),
            Self::Unusable(why) => return Err(Refusal::new(RefusalClass::InvalidKeyError, why.to_string())),
        };
        verified.map_err(|_| Refusal::bad_signature())
    }
}

impl Checker {
    /// Err names what makes the rules unusable: they are a deployment's one secret, or an
    /// identity provider's keys by `kid`, never a mixture that lets a token choose.
    pub fn new(rules: Arc<Rules>) -> Result<Self, &'static str> {
        if rules.reads_jwks() {
            if rules
                .keys
                .iter()
                .any(|k| k.kid.is_none() || k.algorithm != Algorithm::Rs256)
            {
                return Err("a JWKS key needs a kid and checks RS256");
            }
        } else {
            match rules.keys.as_slice() {
                [] => return Err("token rules hold no key"),
                [own] if own.kid.is_none() && own.algorithm == Algorithm::Hs256 => {}
                _ => return Err("a deployment's own tokens have one HS256 secret and no kid"),
            }
        }
        let keys = rules.keys.iter().map(Ready::new).collect();
        Ok(Self { rules, keys })
    }

    pub fn rules(&self) -> &Arc<Rules> {
        &self.rules
    }

    fn decide(&self, token: &str, now: UnixSeconds) -> Refusable<Verdict> {
        let few = || Refusal::decode("Not enough segments");
        // What is signed is the header and payload segments with the dot between them.
        let (signed, signature) = token.rsplit_once('.').ok_or_else(few)?;
        let (header, payload) = signed.split_once('.').ok_or_else(few)?;
        let header = segment(header, "Invalid header padding")?;
        let header = object_of(&header, Segment::Header)?;
        let is_detached = header.get("b64").is_some_and(Value::is_false);
        if is_detached && !payload.is_empty() {
            return Err(Refusal::decode("Payload segment must be empty when 'b64' is false."));
        }
        let payload = segment(payload, "Invalid payload padding")?;
        let signature = segment(signature, "Invalid crypto padding")?;
        check_header(&header)?;
        if is_detached {
            return Err(detached(&header));
        }
        let verify = |key: &Ready, accepted| {
            check_algorithm(&header, accepted)?;
            key.verify(signed.as_bytes(), &signature)
        };
        let claims = if self.rules.reads_jwks() {
            // PyJWT reads the whole token to find its key, so a payload that is no object is
            // refused before the key is looked for.
            let claims = object_of(&payload, Segment::Payload)?;
            let kid = header.get("kid").and_then(Value::string);
            let Some(key) = self.key_named(kid.as_deref(), now) else {
                let kid = kid.map(|kid| kid.into_owned().into());
                return Ok(Verdict::Undecided(Undecided::KeysStale { kid }));
            };
            verify(key, Algorithm::Rs256)?;
            claims
        } else {
            verify(&self.keys[0], Algorithm::Hs256)?;
            object_of(&payload, Segment::Payload)?
        };
        let expires_at = self.check_claims(&claims, now)?;
        Ok(Verdict::Valid(Claims {
            payload: payload.as_slice().into(),
            expires_at,
            generation: self.rules.generation,
        }))
    }

    /// None when the JWKS must be read: its keys' lifetime ended, or no key has the token's kid.
    fn key_named(&self, kid: Option<&[u8]>, now: UnixSeconds) -> Option<&Ready> {
        if self.rules.keys_valid_until.is_some_and(|end| now >= end) {
            return None;
        }
        let kid = kid?;
        let named = |key: &Key| key.kid.as_deref().is_some_and(|held| *held.as_bytes() == *kid);
        self.rules.keys.iter().position(named).map(|at| &self.keys[at])
    }

    /// The claims' checks, in PyJWT's order. Returns the instant the token ends.
    fn check_claims(&self, payload: &Object<'_>, now: UnixSeconds) -> Refusable<Option<UnixSeconds>> {
        for claim in &self.rules.required {
            if payload.get(claim).is_none_or(Value::is_null) {
                return Err(Refusal::missing(claim));
            }
        }
        let now = i128::from(now);
        let leeway = i128::from(self.rules.leeway_s);
        if let Some(iat) = payload.get("iat") {
            let iat = iat.int().ok_or_else(|| {
                let text = "Issued At claim (iat) must be an integer.";
                Refusal::new(RefusalClass::InvalidIssuedAtError, text)
            })?;
            if iat > now + leeway {
                return Err(Refusal::immature("The token is not yet valid (iat)"));
            }
        }
        if let Some(nbf) = payload.get("nbf") {
            let nbf = nbf
                .int()
                .ok_or_else(|| Refusal::decode("Not Before claim (nbf) must be an integer."))?;
            if nbf > now + leeway {
                return Err(Refusal::immature("The token is not yet valid (nbf)"));
            }
        }
        let mut expires_at = None;
        if let Some(exp) = payload.get("exp") {
            let exp = exp
                .int()
                .ok_or_else(|| Refusal::decode("Expiration Time claim (exp) must be an integer."))?;
            if exp <= now - leeway {
                return Err(Refusal::expired());
            }
            // Later than `now - leeway`, so only the far end can be past i64.
            expires_at = Some(UnixSeconds::try_from(exp).unwrap_or(UnixSeconds::MAX));
        }
        self.check_issuer(payload)?;
        self.check_audience(payload)?;
        if payload.get("sub").is_some_and(|sub| sub.string().is_none()) {
            return Err(Refusal::new(
                RefusalClass::InvalidSubjectError,
                "Subject must be a string",
            ));
        }
        if payload.get("jti").is_some_and(|jti| jti.string().is_none()) {
            return Err(Refusal::new(RefusalClass::InvalidJTIError, "JWT ID must be a string"));
        }
        Ok(expires_at)
    }

    fn check_issuer(&self, payload: &Object<'_>) -> Refusable<()> {
        let Some(expected) = &self.rules.issuer else {
            return Ok(());
        };
        let refused = |text| Refusal::new(RefusalClass::InvalidIssuerError, text);
        let iss = payload.get("iss").ok_or_else(|| Refusal::missing("iss"))?;
        let iss = iss
            .string()
            .ok_or_else(|| refused("Payload Issuer (iss) must be a string"))?;
        if *iss == *expected.as_bytes() {
            Ok(())
        } else {
            Err(refused("Invalid issuer"))
        }
    }

    fn check_audience(&self, payload: &Object<'_>) -> Refusable<()> {
        let refused = |text| Refusal::new(RefusalClass::InvalidAudienceError, text);
        let aud = payload.get("aud").filter(|aud| aud.is_truthy());
        let (expected, aud) = match (&self.rules.audience, aud) {
            (None, None) => return Ok(()),
            // A token made for someone, where no audience is expected.
            (None, Some(_)) => return Err(refused("Invalid audience")),
            (Some(_), None) => return Err(Refusal::missing("aud")),
            (Some(expected), Some(aud)) => (expected, aud),
        };
        let named = match aud.elements() {
            Some(elements) => elements.into_iter().map(Value::string).collect(),
            None => aud.string().map(|one| vec![one]),
        };
        let named: Vec<Cow<'_, [u8]>> = named.ok_or_else(|| refused("Invalid claim format in token"))?;
        if expected.iter().any(|e| named.iter().any(|n| **n == *e.as_bytes())) {
            Ok(())
        } else {
            Err(refused("Audience doesn't match"))
        }
    }
}

impl TokenCheck for Checker {
    fn check(&self, token: &str, now: UnixSeconds) -> Verdict {
        self.decide(token, now).unwrap_or_else(Verdict::Refused)
    }
}

/// A segment's bytes: base64url, whole, its last character carrying no stray bits. Padding, which
/// a JWT leaves out and some issuers write, is taken where it is exactly right.
fn segment(text: &str, refusal: &'static str) -> Refusable<Vec<u8>> {
    let bare = text.trim_end_matches('=');
    let padding = text.len() - bare.len();
    if padding > 2 || (padding > 0 && !text.len().is_multiple_of(4)) {
        return Err(Refusal::decode(refusal));
    }
    URL_SAFE_NO_PAD.decode(bare).map_err(|_| Refusal::decode(refusal))
}

fn object_of(bytes: &[u8], segment: Segment) -> Refusable<Object<'_>> {
    let (not_json, not_object) = match segment {
        Segment::Header => ("Invalid header string", "Invalid header string: must be a json object"),
        Segment::Payload => (
            "Invalid payload string",
            "Invalid payload string: must be a json object",
        ),
    };
    match json::document(bytes) {
        Ok(Document::Object(object)) => Ok(object),
        Ok(Document::Other) => Err(Refusal::decode(not_object)),
        Err(_) => Err(Refusal {
            detail: Detail::NotJson(segment),
            ..Refusal::decode(not_json)
        }),
    }
}

fn check_header(header: &Object<'_>) -> Refusable<()> {
    let refused = |text: Cow<'static, str>| Err(Refusal::new(RefusalClass::InvalidTokenError, text));
    if header.get("kid").is_some_and(|kid| kid.string().is_none()) {
        return refused("Key ID header parameter must be a string".into());
    }
    let Some(crit) = header.get("crit") else {
        return Ok(());
    };
    let names = crit.elements().unwrap_or_default();
    if names.is_empty() {
        return refused("Invalid 'crit' header: must be a non-empty list".into());
    }
    for name in names {
        let Some(name) = name.string() else {
            return refused("Invalid 'crit' header: values must be strings".into());
        };
        if *name != *b"b64" {
            let name = String::from_utf8_lossy(&name);
            return refused(format!("Unsupported critical extension: {name}").into());
        }
        if header.get("b64").is_none() {
            return refused("Critical extension 'b64' is missing from headers".into());
        }
    }
    Ok(())
}

/// The refusal of a token whose payload is elsewhere (RFC 7797). `check_header` has passed, so a
/// `crit` that is there names b64.
fn detached(header: &Object<'_>) -> Refusal {
    if header.get("crit").is_none() {
        let text = "The 'b64' header parameter requires 'b64' to be listed in 'crit'.";
        return Refusal::new(RefusalClass::InvalidTokenError, text);
    }
    Refusal::decode(
        "It is required that you pass in a value for the \"detached_payload\" argument to decode a message having \
         the b64 header set to false.",
    )
}

fn check_algorithm(header: &Object<'_>, accepted: Algorithm) -> Refusable<()> {
    let Some(named) = header.get("alg") else {
        return Err(Refusal::new(
            RefusalClass::InvalidAlgorithmError,
            "Algorithm not specified",
        ));
    };
    if named.string().is_some_and(|name| *name == *accepted.name().as_bytes()) {
        Ok(())
    } else {
        Err(Refusal::algorithm_not_allowed())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECRET: &[u8] = b"a-secret-of-this-test-and-no-other";

    fn rules(keys_valid_until: Option<UnixSeconds>, keys: Vec<Key>) -> Rules {
        Rules {
            generation: 4,
            keys,
            keys_valid_until,
            audience: Some(vec!["a".into(), "b".into()]),
            issuer: None,
            required: vec!["exp".into(), "sub".into()],
            leeway_s: 0,
        }
    }

    fn own(secret: &[u8]) -> Key {
        Key {
            kid: None,
            algorithm: Algorithm::Hs256,
            material: Ok(secret.into()),
        }
    }

    fn token(header: &str, payload: &str) -> String {
        let signed = [header, payload].map(|part| URL_SAFE_NO_PAD.encode(part)).join(".");
        let key = hmac::Key::new(hmac::HMAC_SHA256, SECRET);
        let signature = URL_SAFE_NO_PAD.encode(hmac::sign(&key, signed.as_bytes()));
        format!("{signed}.{signature}")
    }

    fn refused(checker: &Checker, token: &str) -> RefusalClass {
        match checker.check(token, 1_000) {
            Verdict::Refused(refusal) => refusal.class,
            other => panic!("{other:?}"),
        }
    }

    const HS256: &str = r#"{"alg":"HS256"}"#;
    const CLAIMS: &str = r#"{"exp":1001,"sub":"u","aud":["x","b"]}"#;

    #[test]
    fn a_token_is_valid_until_its_end() {
        let checker = Checker::new(Arc::new(rules(None, vec![own(SECRET)]))).unwrap();
        let token = token(HS256, CLAIMS);
        let Verdict::Valid(claims) = checker.check(&token, 1_000) else {
            panic!("refused");
        };
        assert_eq!(&*claims.payload, CLAIMS.as_bytes());
        assert_eq!((claims.expires_at, claims.generation), (Some(1_001), 4));
        assert!(matches!(checker.check(&token, 1_001), Verdict::Refused(r) if r == Refusal::expired()));
    }

    #[test]
    fn a_token_not_signed_with_the_secret_is_refused() {
        let checker = Checker::new(Arc::new(rules(None, vec![own(SECRET)]))).unwrap();
        let other = Checker::new(Arc::new(rules(None, vec![own(b"another")]))).unwrap();
        let good = token(HS256, CLAIMS);
        assert_eq!(refused(&other, &good), RefusalClass::InvalidSignatureError);
        let tampered = CLAIMS.replace("\"u\"", "\"root\"");
        let tampered = format!(
            "{}.{}.{}",
            good.split('.').next().unwrap(),
            URL_SAFE_NO_PAD.encode(tampered),
            good.rsplit('.').next().unwrap()
        );
        assert_eq!(refused(&checker, &tampered), RefusalClass::InvalidSignatureError);
        let unsigned = format!("{}.", good.rsplit_once('.').unwrap().0);
        assert_eq!(refused(&checker, &unsigned), RefusalClass::InvalidSignatureError);
        for header in [r#"{"alg":"none"}"#, r#"{"alg":"RS256"}"#, r#"{"alg":null}"#, "{}"] {
            assert_eq!(
                refused(&checker, &token(header, CLAIMS)),
                RefusalClass::InvalidAlgorithmError
            );
        }
    }

    #[test]
    fn keys_past_their_lifetime_give_no_verdict() {
        let held = Key {
            kid: Some("k".into()),
            algorithm: Algorithm::Rs256,
            material: Err("no key".into()),
        };
        let checker = Checker::new(Arc::new(rules(Some(1_001), vec![held]))).unwrap();
        let named = token(r#"{"alg":"RS256","kid":"k"}"#, CLAIMS);
        assert_eq!(refused(&checker, &named), RefusalClass::InvalidKeyError);
        assert!(matches!(
            checker.check(&named, 1_001),
            Verdict::Undecided(Undecided::KeysStale { kid: Some(kid) }) if *kid == *b"k"
        ));
        let unknown = token(r#"{"alg":"HS256","kid":"z"}"#, CLAIMS);
        assert!(matches!(checker.check(&unknown, 1_000), Verdict::Undecided(_)));
    }

    #[test]
    fn rules_never_mix_a_secret_with_public_keys() {
        assert!(Checker::new(Arc::new(rules(Some(0), vec![own(SECRET)]))).is_err());
        assert!(Checker::new(Arc::new(rules(None, vec![own(SECRET), own(SECRET)]))).is_err());
        assert!(Checker::new(Arc::new(rules(None, Vec::new()))).is_err());
        assert!(Checker::new(Arc::new(rules(Some(0), Vec::new()))).is_ok());
    }
}
