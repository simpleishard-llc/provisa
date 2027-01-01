# Copyright (c) 2026 Kenneth Stott
# Canary: 3054b173-4061-4263-bf9d-f6460bf7e3ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How many columns a select item gives, told from the item alone (REQ-2131).

A store gives a name two outputs share to the first of them, so which stored column an output is
rests on every item before it being the columns it is taken for. An engine makes several columns of
one item in ways it adds to (DuckDB: ``unnest`` of a struct, ``COLUMNS``, a star with a pattern), so
an item is one column only where every part of it is known to give one value; any other, a function
not known here included, may be several."""

# Requirements: REQ-039, REQ-2131

from __future__ import annotations

from sqlglot import exp

from provisa.pgcatalog_core.pg17 import FUNCTION_RETURNS

#: The nodes, beside a function's call, that give one value where all they hold does.
_ONE_VALUE = (
    exp.Binary, exp.Unary, exp.Predicate, exp.Column, exp.Identifier, exp.Literal, exp.Null,
    exp.Boolean, exp.Alias, exp.Var, exp.DataType, exp.DataTypeParam, exp.Interval, exp.Bracket,
    exp.Tuple, exp.Window, exp.WindowSpec, exp.Filter, exp.WithinGroup, exp.Where, exp.Order,
    exp.Ordered, exp.Distinct, exp.Lambda, exp.AtTimeZone, exp.JSONPath, exp.JSONPathPart,
    exp.IgnoreNulls, exp.RespectNulls, exp.Comprehension, exp.JSONKeyValue, exp.Placeholder,
    exp.Parameter, exp.SessionParameter, exp.Slice, exp.JSON, exp.BitString, exp.ByteString,
    exp.HexString, exp.National, exp.RawString, exp.UnicodeString,
)  # fmt: skip
#: The rows of their own an item may hold: read as a value, they are one column in every engine.
_ROWS = (exp.Query, exp.Values)
#: The schemas an engine's own functions are called by.
_OWN_SCHEMAS = frozenset({"pg_catalog", "main", "system"})

#: DuckDB's scalar functions, aggregates and scalar macros that PostgreSQL has none of the name of.
_DUCKDB = frozenset(
    """
    abs add age aggregate ago alias apply approx_count_distinct approx_quantile approx_top_k
    arbitrary arg_max arg_max_null arg_max_nulls_last arg_min arg_min_null arg_min_nulls_last
    argmax argmin array_aggr array_aggregate array_apply array_concat array_contains
    array_cosine_distance array_cosine_similarity array_cross_product array_distance
    array_distinct array_dot_product array_extract array_filter array_grade_up array_has
    array_has_all array_has_any array_indexof array_inner_product array_intersect
    array_negative_dot_product array_negative_inner_product array_pop_back array_pop_front
    array_push_back array_push_front array_reduce array_resize array_reverse array_reverse_sort
    array_select array_slice array_sort array_to_string_comma_default array_transform
    array_unique array_value array_where array_zip assert_true avg bar base64 bin binom bit_and
    bit_or bit_position bit_xor bitstring bitstring_agg bitstring_byte_comparable
    can_cast_implicitly cast_to_type ceil ceiling century combine combine_aggr constant_or_null
    contains count_if count_star countif create_sort_key current_catalog current_connection_id
    current_date current_localtime current_localtimestamp current_query_id current_role
    current_transaction_id damerau_levenshtein date_diff date_sub date_trunc datediff datepart
    datesub datetrunc day dayname dayofmonth dayofweek dayofyear days_in_month decade
    decimal_average decimal_division divide editdist3 element_at ends_with entropy enum_code
    enum_range_boundary epoch epoch_ms epoch_ns epoch_us equi_width_bins era error even exp favg
    fdiv filter finalize first flatten floor fmod format_bytes format_pg_type from_base64
    from_binary from_hex from_json from_json_strict fsum gamma gcd generate_series geomean
    geometric_mean get_block_size get_current_time get_current_timestamp get_type getvariable
    grade_up greatest greatest_common_divisor group_concat hamming hash hex histogram
    histogram_exact hive_partition_component hour icu_collate_aa icu_collate_af icu_collate_am
    icu_collate_ar icu_collate_ar_sa icu_collate_as icu_collate_az icu_collate_bal
    icu_collate_be icu_collate_bg icu_collate_blo icu_collate_bn icu_collate_bo icu_collate_br
    icu_collate_bs icu_collate_ca icu_collate_ceb icu_collate_chr icu_collate_cs icu_collate_cu
    icu_collate_cy icu_collate_da icu_collate_de icu_collate_de_at icu_collate_dsb
    icu_collate_dz icu_collate_ee icu_collate_el icu_collate_en icu_collate_en_us icu_collate_eo
    icu_collate_es icu_collate_et icu_collate_fa icu_collate_fa_af icu_collate_ff icu_collate_fi
    icu_collate_fil icu_collate_fo icu_collate_fr icu_collate_fr_ca icu_collate_fy
    icu_collate_ga icu_collate_gl icu_collate_gu icu_collate_ha icu_collate_haw icu_collate_he
    icu_collate_he_il icu_collate_hi icu_collate_hr icu_collate_hsb icu_collate_hu
    icu_collate_hy icu_collate_id icu_collate_id_id icu_collate_ig icu_collate_is icu_collate_it
    icu_collate_ja icu_collate_ka icu_collate_kk icu_collate_kl icu_collate_km icu_collate_kn
    icu_collate_ko icu_collate_kok icu_collate_ku icu_collate_ky icu_collate_lb icu_collate_lij
    icu_collate_lkt icu_collate_ln icu_collate_lo icu_collate_lt icu_collate_lv icu_collate_mk
    icu_collate_ml icu_collate_mn icu_collate_mr icu_collate_ms icu_collate_mt icu_collate_my
    icu_collate_nb icu_collate_nb_no icu_collate_ne icu_collate_nl icu_collate_nn icu_collate_no
    icu_collate_noaccent icu_collate_nso icu_collate_om icu_collate_or icu_collate_pa
    icu_collate_pa_in icu_collate_pl icu_collate_ps icu_collate_pt icu_collate_ro icu_collate_ru
    icu_collate_sa icu_collate_se icu_collate_sgs icu_collate_si icu_collate_sk icu_collate_sl
    icu_collate_smn icu_collate_sq icu_collate_sr icu_collate_sr_ba icu_collate_sr_me
    icu_collate_sr_rs icu_collate_ssy icu_collate_st icu_collate_sv icu_collate_sw
    icu_collate_ta icu_collate_te icu_collate_th icu_collate_tk icu_collate_tn icu_collate_to
    icu_collate_tr icu_collate_ug icu_collate_uk icu_collate_ur icu_collate_uz icu_collate_vi
    icu_collate_vo icu_collate_wae icu_collate_wo icu_collate_xh icu_collate_yi icu_collate_yo
    icu_collate_zh icu_collate_zh_cn icu_collate_zh_hk icu_collate_zh_mo icu_collate_zh_sg
    icu_collate_zh_tw icu_collate_zu icu_sort_key if ilike_escape in_search_path index_key instr
    invoke is_histogram_other_bin isinf isnan isodow isoyear jaccard jaro_similarity
    jaro_winkler_similarity json json_array json_contains json_copy_strftime_if_date
    json_copy_strftime_if_timestamp json_deep_merge json_deserialize_sql json_exists
    json_extract json_extract_string json_group_array json_group_object json_group_structure
    json_insert json_keys json_merge_patch json_merge_patch_diff json_normalize json_pretty
    json_quote json_remove json_replace json_serialize_plan json_serialize_sql json_set
    json_structure json_transform json_transform_strict json_type json_valid json_value julian
    kahan_sum kurtosis kurtosis_pop last last_day lcase lcm least least_common_multiple
    left_grapheme len length length_grapheme levenshtein lgamma like_escape list list_aggr
    list_aggregate list_any_value list_append list_apply list_approx_count_distinct list_avg
    list_bit_and list_bit_or list_bit_xor list_bool_and list_bool_or list_cat list_concat
    list_contains list_cosine_distance list_cosine_similarity list_count list_distance
    list_distinct list_dot_product list_element list_entropy list_extract list_filter list_first
    list_grade_up list_has list_has_all list_has_any list_histogram list_indexof
    list_inner_product list_intersect list_kurtosis list_kurtosis_pop list_last list_mad
    list_max list_median list_min list_mode list_negative_dot_product
    list_negative_inner_product list_pack list_position list_prepend list_product list_reduce
    list_resize list_reverse list_reverse_sort list_select list_sem list_skewness list_slice
    list_sort list_stddev_pop list_stddev_samp list_string_agg list_sum list_transform
    list_unique list_value list_var_pop list_var_samp list_where list_zip listagg ln log log10
    log2 lower ltrim lttb mad make_timestamp_ms make_timestamp_ns make_type map map_concat
    map_contains map_contains_entry map_contains_value map_entries map_extract map_extract_value
    map_from_entries map_keys map_to_pg_oid map_type_id_to_pg_oid map_values max max_by
    md5_number md5_number_lower md5_number_upper mean median microsecond millennium millisecond
    min min_by minute mismatches mod month monthname multiply nanosecond nextafter nfc_normalize normalized_interval
    not_ilike_escape not_like_escape nullif ord overlay parse_dirname parse_dirpath
    parse_duckdb_log_message parse_filename parse_formatted_bytes parse_path path_join pow power
    prefix printf product quantile quantile_cont quantile_disc quarter random range reduce
    regexp_escape regexp_extract regexp_extract_all regexp_full_match remap_struct replace_type
    reservoir_quantile right_grapheme round round_even roundbankers row rtrim second sem set_bit
    sha1 sign signbit skewness sleep_ms split sqrt st_asbinary st_asgeojson st_astext st_aswkb
    st_aswkt st_crs st_geomfromgeojson st_geomfromwkb st_intersects_extent st_setcrs stats
    stddev stddev_pop stddev_samp str_split str_split_regex strftime string_agg string_split
    string_split_regex strip_accents strlen strptime struct_concat struct_contains
    struct_extract struct_extract_at struct_has struct_indexof struct_insert struct_keys
    struct_pack struct_position struct_update struct_values substr substring substring_grapheme
    subtract suffix sum sum_no_overflow sumkahan switch time_bucket timetz_byte_comparable
    timezone timezone_hour timezone_minute to_aggregate_state to_base to_base64 to_binary
    to_centuries to_days to_decades to_hours to_microseconds to_millennia to_milliseconds
    to_minutes to_months to_quarters to_seconds to_weeks to_years today trim trunc try_strptime
    typeof ucase unbin unhex unicode union_extract union_tag union_value unpivot_list upper
    url_decode url_encode user uuid uuidv4 uuidv7 var_pop var_samp variance variant_array_length
    variant_bytes_to_variant variant_comparator variant_contains variant_exists variant_extract
    variant_extract_string variant_group_array variant_group_object variant_keys
    variant_normalize variant_to_parquet_variant variant_type variant_typeof vector_type
    vertex_extract wavg week weekday weekofyear weighted_avg write_log xor year yearweek
    """.split()
)
#: What the parser calls the functions of other engines, and the syntax it reads as a function.
_OF_THE_PARSER = frozenset(
    """
    add_months ai_classify ai_embed ai_generate ai_similarity and approx_percentile_accumulate
    approx_percentile_combine approx_percentile_estimate approx_quantiles
    approx_top_k_accumulate approx_top_k_combine approx_top_k_estimate approx_top_sum
    approximate_similarity array array_all array_any array_compact array_concat_agg
    array_construct_compact array_contained_by array_except array_first array_insert array_last
    array_max array_min array_overlaps array_remove_at array_sum array_union_agg
    array_unique_agg arrays_zip base64_decode_binary base64_decode_string base64_encode
    bitmap_bit_position bitmap_bucket_number bitmap_construct_agg bitmap_count bitmap_or_agg
    bitwise_and_agg bitwise_count bitwise_or_agg bitwise_xor_agg booland boolnot boolor
    boolxor_agg byte_length case cast cast_to_str_type check_json check_xml city_hash64 coalesce
    code_points_to_bytes code_points_to_string collate collation compress connect_by_root
    convert_timezone convert_to_charset cosine_distance coth csc csch current_account
    current_account_name current_available_roles current_client current_datetime
    current_ip_address current_organization_name current_organization_user current_region
    current_role_type current_secondary_roles current_session current_statement current_time
    current_timestamp current_timestamp_l_t_z current_timezone current_transaction
    current_user_id current_version current_warehouse date_bin date_from_parts
    date_from_unix_date date_str_to_date date_to_date_str date_to_di datetime datetime_add
    datetime_diff datetime_sub datetime_trunc decode_case decompress_binary decompress_string
    decrypt decrypt_raw di_to_date dot_product elt encrypt encrypt_raw equal_null
    euclidean_distance exists exploding_generate_series farm_fingerprint float64 from_base
    from_base32 from_iso8601_date from_iso8601_timestamp from_iso8601_timestamp_nanos
    generate_date_array generate_timestamp_array get_extract get_ignore_case grouping
    grouping_id hash_agg hex_decode_string hll int64 is_array is_ascii is_null_value
    j_s_o_n_array j_s_o_n_array_agg j_s_o_n_b_contains_all_top_keys
    j_s_o_n_b_contains_any_top_keys j_s_o_n_b_contains_top_key j_s_o_n_b_delete_at_path
    j_s_o_n_b_object_agg j_s_o_n_b_path_exists j_s_o_n_bool j_s_o_n_cast j_s_o_n_exists
    j_s_o_n_keys_at_depth j_s_o_n_object j_s_o_n_object_agg j_s_o_n_value_array
    jarowinkler_similarity json_array_append json_array_contains json_array_insert
    json_extract_array json_extract_scalar json_format jsonb_extract jsonb_extract_scalar lag
    lax_bool lax_float64 lax_int64 lax_string lead localtime localtimestamp lower_hex
    m_d5_number_lower64 m_d5_number_upper64 manhattan_distance map_cat map_contains_key
    map_delete map_insert map_pick map_size match_against md5_digest minhash minhash_combine
    months_between nanvl negative next_day next_value_for normal number_to_str nvl2 object_agg
    object_id object_insert object_transform or pad parse_bignumeric parse_datetime parse_ip
    parse_json parse_numeric parse_time parse_url percentile_cont percentile_disc previous_day
    randn randstr range_bucket range_n reg_domain regexp_i_like regexp_split regr_valx regr_valy
    rint rtrimmed_length s_h_a1_digest s_h_a2_digest safe_add safe_convert_bytes_to_string
    safe_divide safe_multiply safe_negate safe_subtract search_ip sec sech seq1 seq2 seq4 seq8
    sha2 shuffle soundex soundex_p123 space st_distance st_point standard_hash str_position
    str_to_date str_to_map str_to_time str_to_unix string strip_null_value strtok
    strtok_to_array struct stuff substring_index systimestamp time_add time_diff time_from_parts
    time_slice time_str_to_date time_str_to_time time_str_to_unix time_sub time_to_str
    time_to_time_str time_to_unix time_trunc timestamp_add timestamp_from_parts
    timestamp_ltz_from_parts timestamp_sub timestamp_trunc timestamp_tz_from_parts timestampdiff
    to_array to_base32 to_boolean to_code_points to_decfloat to_double to_map to_variant
    transform try try_base64_decode_binary try_base64_decode_string try_cast
    try_hex_decode_binary try_hex_decode_string try_to_decfloat ts_or_di_to_di ts_or_ds_add
    ts_or_ds_diff ts_or_ds_to_date ts_or_ds_to_date_str ts_or_ds_to_datetime ts_or_ds_to_time
    ts_or_ds_to_timestamp uniform unix_date unix_micros unix_millis unix_seconds unix_to_str
    unix_to_time unix_to_time_str utc_date utc_time utc_timestamp var_map week_start
    weight_string xmlelement xmlget year_of_week year_of_week_iso zipf
    """.split()
)
#: Provisa's own, and the forms its dialects read.
_OF_PROVISA = frozenset(
    """
    cosine_similarity embed json_array json_arrayagg json_exists json_objectagg json_query json_value provisa_json_member
    provisa_object_items provisa_xml
    xmlexists xmlparse xmlpi xmlroot xmlserialize
    """.split()
)
#: The functions of the extensions PostgreSQL and DuckDB most often carry.
_OF_EXTENSIONS = frozenset(
    """
    crypt digest hmac show_trgm similarity strict_word_similarity unaccent uuid_generate_v1
    uuid_generate_v4 word_similarity
    st_area st_asbinary st_asgeojson st_astext st_azimuth st_buffer st_centroid st_contains
    st_covers st_crosses st_difference st_disjoint st_distance st_distance_sphere
    st_distancesphere st_dwithin st_envelope st_equals st_flipcoordinates st_geogfromtext
    st_geometrytype st_geomfromgeojson st_geomfromtext st_geomfromwkb st_intersection
    st_intersects st_isvalid st_length st_makeenvelope st_makeline st_makepoint st_makevalid
    st_npoints st_overlaps st_perimeter st_point st_pointonsurface st_setsrid st_simplify
    st_srid st_touches st_transform st_union st_within st_x st_y st_z
    """.split()
)
#: The functions known to give one value. PostgreSQL's ``unnest`` gives one column; DuckDB's gives
#: one for each field of a struct.
ONE_VALUE_FUNCTIONS = (
    frozenset(name.lower() for name in FUNCTION_RETURNS)
    | _DUCKDB
    | _OF_THE_PARSER
    | _OF_PROVISA
    | _OF_EXTENSIONS
) - {"unnest"}


def gives_one_column(
    item: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    expands: bool = True,
) -> bool:
    """Whether the select item ``item`` is known to be exactly one column: in every engine, or, not
    ``expands``, in PostgreSQL, where only a star of columns or of fields is several."""
    if not expands:
        held = item.unalias()
        if isinstance(held, exp.Dot):
            held = held.expression
        return not isinstance(held.this if isinstance(held, exp.Column) else held, exp.Star)
    return all(_one_value(node) for node in item.walk(prune=lambda n: isinstance(n, _ROWS)))


def is_quantifier(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is the ALL of a comparison with every value of an array (``a <> ALL(b)``),
    which the parser reads as a call by that name, as it does not ``a = ANY(b)``."""
    return (
        isinstance(node, exp.Anonymous)
        and node.name.lower() == "all"
        and isinstance(node.parent, exp.Predicate)
        and isinstance(node.parent, exp.Binary)
        and node.parent.expression is node
    )


def _one_value(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` gives one value where every node it holds does."""
    if isinstance(node, _ROWS):
        return True
    if isinstance(node, exp.Star):  # COUNT(*) counts rows; any other star is columns
        return isinstance(node.parent, exp.Count) and not any(node.args.values())
    if is_quantifier(node):
        return True
    if isinstance(node, exp.Func):
        named = isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc))
        names = {node.name.lower()} if named else {name.lower() for name in node.sql_names()}
        return not names.isdisjoint(ONE_VALUE_FUNCTIONS) and _of_the_engine(node)
    return isinstance(node, _ONE_VALUE)


def _of_the_engine(call: exp.Func) -> bool:
    """Whether ``call`` is written with no schema, or with one that holds an engine's own."""
    parent = call.parent
    if not isinstance(parent, exp.Dot) or parent.expression is not call:
        return True
    return all(name.name.lower() in _OWN_SCHEMAS for name in parent.this.find_all(exp.Identifier))
