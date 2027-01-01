// A read named by the whole of its target: JSON:API's (provisa/api/jsonapi/generator.py) and OData's
// (provisa/api/odata/router.py), each a `GET`. Their documents write the request's own query string into
// their links, so a read that differs in any of it is another read, and none binds a value of it.
//
// Python's, whatever they say: a path that is escaped, and a parameter the endpoint does not read, which
// the middleware may (`role`).

use std::borrow::Cow;

use crate::json::Body;
use crate::rest::is_plain;
use crate::sparql::decoded;

const JSONAPI: &str = "application/vnd.api+json";
/// The parameters a JSON:API read takes, each alone or as a family (`page[size]`).
const FAMILIES: [&str; 9] = ["sort", "include", "fields", "page", "filter", "aggregate", "params", "groupBy", "includeNodes"];

/// Whether `path` is a table's, or one resource's of it, over JSON:API.
pub fn is_resource(path: &str) -> bool {
    let Some(names) = path.strip_prefix("/data/jsonapi/") else { return false };
    let names: Vec<&str> = names.split('/').collect();
    matches!(names.len(), 2 | 3) && names.iter().all(|name| is_plain(name)) && (names.len() == 2 || names[1] != "commands")
}

/// Whether `path` is an entity set's, or a navigation's from one entity, over OData.
pub fn is_entity_set(path: &str) -> bool {
    let Some(names) = path.strip_prefix("/data/odata/") else { return false };
    match names.split_once('/') {
        None => is_plain(names),
        Some((address, navigation)) => is_plain(&address.replace(['(', ')', '\'', '=', ','], "_")) && is_plain(navigation),
    }
}

pub fn jsonapi(target: &str) -> Option<Body<'_>> {
    let known = |name: &str| FAMILIES.contains(&name.split('[').next().unwrap_or_default());
    named(target, known).then(|| of(Cow::Borrowed(target)))
}

/// An OData read's document names the service as the client reached it: by `host`, and its scheme
/// (`Ask::over`).
pub fn odata<'a>(target: &'a str, host: Option<&str>) -> Option<Body<'a>> {
    let query = format!("{}\0{target}", host?);
    named(target, |name| name.starts_with('$')).then(|| of(Cow::Owned(query)))
}

fn of(query: Cow<'_, str>) -> Body<'_> {
    Body { query, operation: None, variables: Vec::new(), written: Vec::new(), sql: None, sparql: None }
}

/// Whether each parameter of `target` is one the endpoint reads.
fn named(target: &str, known: impl Fn(&str) -> bool) -> bool {
    let Some((_, string)) = target.split_once('?') else { return true };
    let names = string.split('&').map(|pair| pair.split('=').next().unwrap_or_default());
    string.bytes().all(|b| b.is_ascii_graphic()) && names.map(|name| decoded(name.as_bytes())).all(|name| name.is_some_and(|name| known(&name)))
}

/// Whether an `Accept` is served JSON:API's document (`negotiation.accept_refusal`): each media range it
/// names is JSON:API's own with no parameter, or holds it.
pub fn accepts_jsonapi(accept: &str) -> bool {
    accept.split(',').map(str::trim).all(|kind| kind.eq_ignore_ascii_case(JSONAPI) || matches!(kind, "*/*" | "application/*"))
}

/// Whether a `Content-Type` is one JSON:API may refuse: its own with a parameter.
pub fn may_be_refused(kind: &str) -> bool {
    kind.contains(';') && kind.to_ascii_lowercase().contains(JSONAPI)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_is_a_table_s_one_resource_s_or_an_entity_set_s() {
        for path in ["/data/jsonapi/sales/orders", "/data/jsonapi/sales/orders/1"] {
            assert!(is_resource(path), "{path}");
        }
        for path in ["/data/jsonapi/openapi.json", "/data/jsonapi/s/commands/c", "/data/jsonapi/s/o/a%20b", "/data/jsonapi/s/o/", "/data/jsonapi/s/o/1/2"] {
            assert!(!is_resource(path), "{path}");
        }
        for path in ["/data/odata/orders", "/data/odata/orders(1)/lines", "/data/odata/orders(a='x',b=2)/lines"] {
            assert!(is_entity_set(path), "{path}");
        }
        for path in ["/data/odata", "/data/odata/", "/data/odata/$metadata", "/data/odata/orders/$count", "/data/odata/orders(1)", "/data/odata/o('a/b')/lines"] {
            assert!(!is_entity_set(path), "{path}");
        }
    }

    #[test]
    fn a_read_is_named_by_all_of_its_target() {
        let target = "/data/jsonapi/s/o?page%5Bsize%5D=2&filter[id]=1&sort=-id";
        assert_eq!(jsonapi(target).unwrap().query, target);
        assert_eq!(jsonapi("/data/jsonapi/s/o").unwrap().query, "/data/jsonapi/s/o");
        for string in ["", "role=x", "ro%6Ce=x", "domains=x", "sort=a&&sort=b", "sort=\u{e9}", "sort%=1"] {
            assert!(jsonapi(&format!("/data/jsonapi/s/o?{string}")).is_none(), "{string}");
        }
        let target = "/data/odata/orders?$top=1&%24filter=id%20eq%201";
        assert_eq!(odata(target, Some("a:1")).unwrap().query, format!("a:1\0{target}"));
        assert!(odata(target, None).is_none());
        assert!(odata("/data/odata/orders?role=x", Some("a")).is_none());
    }

    #[test]
    fn json_api_s_own_media_type_is_negotiated_as_python_does() {
        for (accept, served) in [
            ("application/vnd.api+json", true),
            ("application/vnd.api+json, */*", true),
            ("application/*", true),
            ("application/vnd.api+json;profile=x", false),
            ("application/json", false),
            ("text/csv, */*", false),
            ("", false),
        ] {
            assert_eq!(accepts_jsonapi(accept), served, "{accept:?}");
        }
        assert!(may_be_refused("application/vnd.api+JSON; ext=x"));
        assert!(!may_be_refused("application/vnd.api+json"));
        assert!(!may_be_refused("application/json; charset=utf-8"));
    }
}
