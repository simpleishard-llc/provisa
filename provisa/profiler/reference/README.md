# Classification reference lists

The profiler's reference classification kinds (`provisa/profiler/classification_kinds.yaml`) test
a column's sampled values against these lists. Each file holds one normalised value per line:
trimmed, case-folded, with inner spaces collapsed.

| File | Holds | From |
|---|---|---|
| `countries.txt.gz` | Country names | GeoNames `countryInfo.txt`, Country column |
| `country_codes.txt.gz` | ISO 3166 alpha-2 and alpha-3 codes | GeoNames `countryInfo.txt` |
| `currency_codes.txt.gz` | ISO 4217 codes of the countries' currencies | GeoNames `countryInfo.txt` |
| `language_codes.txt.gz` | ISO 639-1 codes and both ISO 639-2 forms | GeoNames `iso-languagecodes.txt` |
| `cities.txt.gz` | Names of cities of 15,000 people or more | GeoNames `cities15000.txt`, name and asciiname |
| `given_names.txt.gz` | Given names in every language and script Wikidata records | Wikidata given-name items borne by two or more people, native label (P1705) |
| `family_names.txt.gz` | Family names in every language and script Wikidata records | Wikidata family-name items borne by two or more people, native label; US Census 2010 surnames of 300 people or more |
| `street_types.txt.gz` | Words that end a street name | USPS Publication 28 Appendix C1 street suffixes and abbreviations; common English forms |
| `street_prefixes.txt.gz` | Words that begin a street name (Rue, Calle, Via, ulica) | Compiled in the build script |
| `street_endings.txt.gz` | Endings of compound street names (Straße, Gracht, Gade) | Compiled in the build script |

`scripts/build_classification_reference.py` writes the GeoNames lists from the GeoNames dump files;
`scripts/build_name_street_reference.py` fetches the Wikidata and Census sources and writes the name
and street lists. Do not edit them by hand; run the scripts.

## Attribution

The lists are derived from the [GeoNames](https://www.geonames.org/) geographical database, used
under the [Creative Commons Attribution 4.0 International License](https://creativecommons.org/licenses/by/4.0/).
The name lists are derived from [Wikidata](https://www.wikidata.org/) (CC0 1.0) and the US Census
Bureau's 2010 surname file (a US government work, public domain). The street-type list holds the
USPS Publication 28 street suffixes (a US government work, public domain).
See `THIRD_PARTY_NOTICES` in this directory.
