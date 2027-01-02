# Copyright (c) 2026 Kenneth Stott
# Canary: 9b0d7b16-9915-4645-b263-64aa0f2f51e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The functions an engine ships, by name in lower case (REQ-870): what a statement may call beside
PostgreSQL's own (``pgcatalog_core.pg17_procs``). Each list is what the engine itself answers with
nothing added to it -- DuckDB's ``duckdb_functions()``, ClickHouse's ``system.functions``, and
Trino's published list for the version served -- less the names PostgreSQL has and those that read
or act on the engine itself (``transpiler.server_functions``). DuckDB's and ClickHouse's are held
to their engines by tests/unit/test_shipped_functions.py. An extension's functions are in none of
them; those of the subtypes Provisa declares are a list of their own. Their types are listed so
too: a cast to one runs no function a source defines."""

# Requirements: REQ-870, REQ-1156

from __future__ import annotations

#: What DuckDB's parser and binder answer as a call and ``duckdb_functions()`` does not list.
DUCKDB_BOUND = frozenset({"grouping_id", "ifnull", "try", "unlist", "unpack"})

#: DuckDB's functions of a value, aggregates and macros.
DUCKDB = frozenset(
    """
    __between __cast __internal_barrier __internal_compress_geometry_point
    __internal_compress_integral_ubigint __internal_compress_integral_uinteger
    __internal_compress_integral_usmallint __internal_compress_integral_utinyint
    __internal_compress_string_hugeint __internal_compress_string_ubigint
    __internal_compress_string_uhugeint __internal_compress_string_uinteger
    __internal_compress_string_usmallint __internal_compress_string_utinyint
    __internal_compressed_materialization_cast __internal_decompress_geometry_point
    __internal_decompress_integral_bigint __internal_decompress_integral_hugeint
    __internal_decompress_integral_integer __internal_decompress_integral_smallint
    __internal_decompress_integral_ubigint __internal_decompress_integral_uhugeint
    __internal_decompress_integral_uinteger __internal_decompress_integral_usmallint
    __internal_decompress_string __internal_json_copy_to_geojson __internal_json_copy_to_json
    __internal_tablefilter_bloom_filter __internal_tablefilter_dynamic
    __internal_tablefilter_optional __internal_tablefilter_prefix_range
    __internal_tablefilter_selectivity_optional add aggregate ago alias apply
    approx_count_distinct approx_quantile approx_top_k arbitrary arg_max arg_max_null
    arg_max_nulls_last arg_min arg_min_null arg_min_nulls_last argmax argmin array_aggr
    array_aggregate array_apply array_concat array_contains array_cosine_distance
    array_cosine_similarity array_cross_product array_distance array_distinct array_dot_product
    array_extract array_filter array_grade_up array_has array_has_all array_has_any
    array_indexof array_inner_product array_intersect array_negative_dot_product
    array_negative_inner_product array_pop_back array_pop_front array_push_back array_push_front
    array_reduce array_resize array_reverse array_reverse_sort array_select array_slice
    array_sort array_to_string_comma_default array_transform array_unique array_value
    array_where array_zip assert_true bar base64 bin binom bit_position bitstring bitstring_agg
    bitstring_byte_comparable can_cast_implicitly cast_to_type century collate_aa collate_af
    collate_am collate_ar collate_ar_sa collate_as collate_az collate_bal collate_be collate_bg
    collate_blo collate_bn collate_bo collate_br collate_bs collate_ca collate_ceb collate_chr
    collate_cs collate_cu collate_cy collate_da collate_de collate_de_at collate_dsb collate_dz
    collate_ee collate_el collate_en collate_en_us collate_eo collate_es collate_et collate_fa
    collate_fa_af collate_ff collate_fi collate_fil collate_fo collate_fr collate_fr_ca
    collate_fy collate_ga collate_gl collate_gu collate_ha collate_haw collate_he collate_he_il
    collate_hi collate_hr collate_hsb collate_hu collate_hy collate_id collate_id_id collate_ig
    collate_is collate_it collate_ja collate_ka collate_kk collate_kl collate_km collate_kn
    collate_ko collate_kok collate_ku collate_ky collate_lb collate_lij collate_lkt collate_ln
    collate_lo collate_lt collate_lv collate_mk collate_ml collate_mn collate_mr collate_ms
    collate_mt collate_my collate_nb collate_nb_no collate_ne collate_nl collate_nn collate_no
    collate_noaccent collate_nso collate_om collate_or collate_pa collate_pa_in collate_pl
    collate_ps collate_pt collate_ro collate_ru collate_sa collate_se collate_sgs collate_si
    collate_sk collate_sl collate_smn collate_sq collate_sr collate_sr_ba collate_sr_me
    collate_sr_rs collate_ssy collate_st collate_sv collate_sw collate_ta collate_te collate_th
    collate_tk collate_tn collate_to collate_tr collate_ug collate_uk collate_ur collate_uz
    collate_vi collate_vo collate_wae collate_wo collate_xh collate_yi collate_yo collate_zh
    collate_zh_cn collate_zh_hk collate_zh_mo collate_zh_sg collate_zh_tw collate_zu combine
    combine_aggr constant_or_null contains count_if count_star countif create_sort_key
    current_catalog current_connection_id current_date current_localtime current_localtimestamp
    current_query_id current_role damerau_levenshtein date_diff date_sub datediff datepart
    datesub datetrunc day dayname dayofmonth dayofweek dayofyear days_in_month decade
    decimal_average decimal_division divide editdist3 element_at ends_with entropy enum_code
    enum_range_boundary epoch epoch_ms epoch_ns epoch_us equi_width_bins era error even favg
    fdiv fill filter finalize first flatten fmod format_bytes format_pg_type
    formatreadabledecimalsize formatreadablesize from_base64 from_binary from_hex from_json
    from_json_strict fsum gamma geomean geometric_mean get_current_time get_current_timestamp
    get_type grade_up greatest greatest_common_divisor group_concat hamming hash hex histogram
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
    icu_collate_zh_tw icu_collate_zu icu_sort_key if ilike_escape in_search_path instr invoke
    is_histogram_other_bin isinf isnan isodow isoyear jaccard jaro_similarity
    jaro_winkler_similarity json json_array json_contains json_copy_strftime_if_date
    json_copy_strftime_if_timestamp json_deep_merge json_deserialize_sql json_exists
    json_extract json_extract_string json_group_array json_group_object json_group_structure
    json_insert json_keys json_merge_patch json_merge_patch_diff json_normalize json_pretty
    json_quote json_remove json_replace json_serialize_sql json_set json_structure
    json_transform json_transform_strict json_type json_valid json_value julian kahan_sum
    kurtosis kurtosis_pop last last_day lcase least least_common_multiple left_grapheme len
    length_grapheme levenshtein lgamma list list_aggr list_aggregate list_any_value list_append
    list_apply list_approx_count_distinct list_avg list_bit_and list_bit_or list_bit_xor
    list_bool_and list_bool_or list_cat list_concat list_contains list_cosine_distance
    list_cosine_similarity list_count list_distance list_distinct list_dot_product list_element
    list_entropy list_extract list_filter list_first list_grade_up list_has list_has_all
    list_has_any list_histogram list_indexof list_inner_product list_intersect list_kurtosis
    list_kurtosis_pop list_last list_mad list_max list_median list_min list_mode
    list_negative_dot_product list_negative_inner_product list_pack list_position list_prepend
    list_product list_reduce list_resize list_reverse list_reverse_sort list_select list_sem
    list_skewness list_slice list_sort list_stddev_pop list_stddev_samp list_string_agg list_sum
    list_transform list_unique list_value list_var_pop list_var_samp list_where list_zip listagg
    log2 lttb mad make_timestamp_ms make_timestamp_ns make_type map map_concat map_contains
    map_contains_entry map_contains_value map_entries map_extract map_extract_value
    map_from_entries map_keys map_to_pg_oid map_type_id_to_pg_oid map_values max_by
    md5_number md5_number_lower md5_number_upper mean median microsecond millennium millisecond
    min_by minute mismatches month monthname multiply nanosecond nextafter nfc_normalize normalized_interval
    not_ilike_escape not_like_escape nullif ord parse_dirname parse_dirpath
    parse_duckdb_log_message parse_filename parse_formatted_bytes parse_path path_join prefix
    printf product quantile quantile_cont quantile_disc quarter range rank_dense reduce
    regexp_escape regexp_extract regexp_extract_all regexp_full_match remap_struct replace_type
    reservoir_quantile right_grapheme round_even roundbankers row second sem sha1 signbit
    skewness split st_asbinary st_asgeojson st_astext st_aswkb st_aswkt st_crs
    st_geomfromgeojson st_geomfromwkb st_intersects_extent st_setcrs str_split str_split_regex
    strftime string_split string_split_regex strip_accents strlen strptime struct_concat
    struct_contains struct_extract struct_extract_at struct_has struct_indexof struct_insert
    struct_keys struct_pack struct_position struct_update struct_values substring_grapheme
    subtract suffix sum_no_overflow sumkahan switch time_bucket timetz_byte_comparable
    timezone_hour timezone_minute to_aggregate_state to_base to_base64 to_binary to_centuries
    to_days to_decades to_hours to_microseconds to_millennia to_milliseconds to_minutes
    to_months to_quarters to_seconds to_weeks to_years today trim try_strptime typeof ucase
    unbin unhex unicode union_extract union_tag union_value unpivot_list url_decode url_encode
    user uuid uuidv4 uuidv7 variant_array_length variant_bytes_to_variant variant_comparator
    variant_contains variant_exists variant_extract variant_extract_string variant_group_array
    variant_group_object variant_keys variant_normalize variant_to_parquet_variant variant_type
    variant_typeof vector_type vertex_extract wavg week weekday weekofyear weighted_avg xor year
    yearweek
    """.split()
)

#: ClickHouse's functions of a value.
CLICKHOUSE = frozenset(
    """
    __actionname __applyfilter __bitboolmaskand __bitboolmaskor __bitswaplasttwo __bitwrapperfunc
    __divideintegers __getscalar __groupingforcube __groupingforgroupingsets __groupingforrollup
    __groupingordinary __patchpartitionid __scalarsubqueryresult __toyearcalendaronly _cast
    accuratecast accuratecastordefault accuratecastornull adddate adddays addhours addinterval
    addmicroseconds addmilliseconds addminutes addmonths addnanoseconds addquarters addseconds
    addtupleofintervals addweeks addyears aes_decrypt_mysql aes_encrypt_mysql alphatokens and
    appendtrailingcharifabsent areacartesian areaspherical array array_union arrayall arrayauc
    arrayaucpr arrayautocorrelation arrayavg arraybottomk arraycombinations arraycompact arrayconcat
    arraycount arraycumsum arraycumsumnonnegative arraydifference arraydistinct arraydotproduct
    arrayelement arrayelementornull arrayenumerate arrayenumeratedense arrayenumeratedenseranked
    arrayenumerateuniq arrayenumerateuniqranked arrayexcept arrayexists arrayfill arrayfilter
    arrayfirst arrayfirstindex arrayfirstornull arrayflatten arrayflattenedlength arrayfold
    arrayintersect arrayjaccardindex arrayjoin arraylast arraylastindex arraylastornull
    arraylevenshteindistance arraylevenshteindistanceweighted arraymap arraymax arraymaxindex
    arraymin arrayminindex arraynormalizedgini arraypackbitgroupstofixedstring
    arraypackbitgroupstostring arraypackbitgroupstouint64 arraypackbitstofixedstring
    arraypackbitstostring arraypackbitstouint64 arraypartialpermutations arraypartialreversesort
    arraypartialshuffle arraypartialsort arraypermutations arraypopback arraypopfront arrayprauc
    arrayproduct arraypushback arraypushfront arrayrandomsample arrayreduce arrayreduceinranges
    arrayremove arrayremoveat arrayresize arrayreverse arrayreversefill arrayreversesort
    arrayreversesplit arrayrocauc arrayrotateleft arrayrotateright arrayshiftleft arrayshiftright
    arrayshingles arrayshuffle arraysimilarity arrayslice arraysort arraysplit arraystringconcat
    arraysum arraysymmetricdifference arraytopk arraytranspose arrayunion arrayuniq
    arraywithconstant arrayzip arrayzipunaligned assigncentroid assumenotnull avg2 bar base32decode
    base32encode base58decode base58encode base64decode base64encode base64urldecode base64urlencode
    basename bin bitcount bithammingdistance bitmapand bitmapandcardinality bitmapandnot
    bitmapandnotcardinality bitmapbuild bitmapcardinality bitmapcontains bitmaphasall bitmaphasany
    bitmapmax bitmapmin bitmapor bitmaporcardinality bitmapsubsetinrange bitmapsubsetlimit
    bitmaptoarray bitmaptransform bitmapxor bitmapxorcardinality bitmasktoarray bitmasktolist
    bitpositionstoarray bitrotateleft bitrotateright bitslice bittest bittestall bittestany
    bitwise_and bitwise_or bitwise_xor blocknumber blockserializedsize blocksize bytehammingdistance
    bytesize byteslice byteswap casefoldutf8 casewithexpr casewithexpression casewithoutexpr
    casewithoutexpression cast changeday changehour changeminute changemonth changesecond changeyear
    cityhash64 clamp coalesce coloroklabtosrgb coloroklchtosrgb colorsrgbtooklab colorsrgbtooklch
    comparesubstrings concatassumeinjective concatwithseparator concatwithseparatorassumeinjective
    connection_id connectionid conv convertcharset cosinedistance cosinedistancetransposed
    cosinedistancetransposedquantized countdigits countequal countmatches
    countmatchescaseinsensitive countsubstrings countsubstringscaseinsensitive
    countsubstringscaseinsensitiveutf8 crc32 crc32ieee crc64 curdate current_date current_query_id
    current_timestamp current_timezone currentdatabase currentqueryid currentschemas cutfragment
    cutipv6 cutquerystring cutquerystringandfragment cuttofirstsignificantsubdomain
    cuttofirstsignificantsubdomaincustom cuttofirstsignificantsubdomaincustomrfc
    cuttofirstsignificantsubdomaincustomwithwww cuttofirstsignificantsubdomaincustomwithwwwrfc
    cuttofirstsignificantsubdomainrfc cuttofirstsignificantsubdomainwithwww
    cuttofirstsignificantsubdomainwithwwwrfc cuturlparameter cutwww dameraulevenshteindistance
    database date_diff date_format datediff datename datetime64tosnowflakeid datetimetosnowflakeid
    datetimetouuidv7 datetrunc day day_of_month day_of_week day_of_year dayofmonth dayofweek
    dayofyear decodehtmlcomponent decodequotedprintable decodeurlcomponent decodeurlformcomponent
    decodexmlcomponent decrypt defaultvalueofargumenttype defaultvalueoftypename demangle
    dequantizeint8tobfloat16 digits distancecosine distancecosinetransposed distancel1 distancel2
    distancel2squared distancel2transposed distancelinf distancelp divide dividedecimal divideexact
    divideornull domain domainrfc domainwithoutwww domainwithoutwwwrfc dotproduct
    dotproducttransposed dotproducttransposedquantized dumpcolumnstructure dynamicelement
    dynamictype e editdistance editdistanceratio editdistanceratioutf8 editdistanceutf8 empty
    emptyarraydate emptyarraydatetime emptyarrayfloat32 emptyarrayfloat64 emptyarrayint16
    emptyarrayint32 emptyarrayint64 emptyarrayint8 emptyarraystring emptyarraytosingle
    emptyarrayuint16 emptyarrayuint32 emptyarrayuint64 emptyarrayuint8 encodequotedprintable
    encodeurlcomponent encodeurlformcomponent encodexmlcomponent encrypt ends_with endswith
    endswithcaseinsensitive endswithcaseinsensitiveutf8 endswithutf8 equals errorcodetoname
    evalmlmethod exp10 exp2 extractall extractallgroups extractallgroupshorizontal
    extractallgroupsvertical extractgroups extractkeyvaluepairs extractkeyvaluepairswithescaping
    extracttextfromhtml extracturlparameter extracturlparameternames extracturlparameters
    farmfingerprint64 farmhash64 finalizeaggregation financialinternalrateofreturn
    financialinternalrateofreturnextended financialnetpresentvalue financialnetpresentvalueextended
    firstline firstnondefault firstsignificantsubdomain firstsignificantsubdomaincustom
    firstsignificantsubdomaincustomrfc firstsignificantsubdomainrfc flatten flattentuple
    flipcoordinates format_bytes format_datetime formatdatetime formatdatetimeinjodasyntax
    formatquery formatqueryfromjson formatqueryornull formatquerysingleline
    formatquerysinglelineornull formatreadabledecimalsize formatreadablequantity formatreadablesize
    formatreadabletimedelta formatrow formatrownonewline fragment from_base32 from_base64
    from_base64url from_days from_hex from_unixtime from_utc_timestamp fromdayssinceyearzero
    fromdayssinceyearzero32 frommodifiedjulianday frommodifiedjuliandayornull fromunixtimestamp
    fromunixtimestamp64micro fromunixtimestamp64milli fromunixtimestamp64nano
    fromunixtimestamp64second fromunixtimestampinjodasyntax fromutctimestamp fuzzbits fuzzquery
    gccmurmurhash generaterandomstructure generatesnowflakeid generateulid generateuuidv4
    generateuuidv7 geodistance geohashdecode geohashencode geohashesinbox geometryintersectcartesian
    geometryintersectspherical geotoh3 geotomgrs geotoutm getsizeofenumtype getsubcolumn
    gettypeserializationstreams globalin globalinignoreset globalnotin globalnotinignoreset
    globalnotnullin globalnotnullinignoreset globalnullin globalnullinignoreset greatcircleangle
    greatcircledistance greater greaterorequals greatest h3cellaream2 h3cellarearads2 h3distance
    h3edgeangle h3edgelengthkm h3edgelengthm h3exactedgelengthkm h3exactedgelengthm
    h3exactedgelengthrads h3getbasecell h3getdestinationindexfromunidirectionaledge h3getfaces
    h3getindexesfromunidirectionaledge h3getoriginindexfromunidirectionaledge h3getpentagonindexes
    h3getres0indexes h3getresolution h3getunidirectionaledge h3getunidirectionaledgeboundary
    h3getunidirectionaledgesfromhexagon h3hexareakm2 h3hexaream2 h3hexring h3indexesareneighbors
    h3ispentagon h3isresclassiii h3isvalid h3kring h3line h3numhexagons h3pointdistkm h3pointdistm
    h3pointdistrads h3polygontocells h3polygontocellswithcontainment h3tocenterchild h3tochildren
    h3togeo h3togeoboundary h3toparent h3tostring h3unidirectionaledgeisvalid halfmd5 has hasall
    hasalltoken hasalltokens hasany hasanytoken hasanytokens hasphrase hassubsequence
    hassubsequencecaseinsensitive hassubsequencecaseinsensitiveutf8 hassubsequenceutf8 hassubstr
    hastoken hastokencaseinsensitive hastokencaseinsensitiveornull hastokenornull hex highlight
    highlightquery hilbertdecode hilbertencode hivehash hmac hop hopend hopstart hour hypot
    icebergbucket icebergday iceberghash iceberghour icebergmonth icebergtruncate icebergyear
    identity if ifnotfinite ifnull ignore ilike in indexhint indexof indexofassumesorted inet6_aton
    inet6_ntoa inet_aton inet_ntoa inignoreset initcaputf8 initial_query_id initial_query_start_time
    initializeaggregation initialqueryid initialquerystarttime instr intdiv intdivornull
    intdivorzero intexp10 intexp2 inthash32 inthash64 ipcryptdecrypt ipcryptencrypt
    ipcryptprefixdecrypt ipcryptprefixencrypt ipv4cidrtorange ipv4numtostring ipv4numtostringclassc
    ipv4stringtonum ipv4stringtonumordefault ipv4stringtonumornull ipv4toipv6 ipv6cidrtorange
    ipv6numtostring ipv6stringtonum ipv6stringtonumordefault ipv6stringtonumornull is_finite
    is_infinite is_nan isascii isconstant isdecimaloverflow isdistinctfrom
    isdynamicelementinshareddata isinfinite isipaddressinrange isipv4string isipv6string
    ismergetreepartcoveredby isnan isnotdistinctfrom isnotnull isnull isnullable isprime
    isprobableprime isvalidascii isvalidjson isvalidutf8 iszeroornull jarosimilarity
    jarowinklersimilarity javahash javahashutf16le json_exists json_query json_remove json_value
    jsonallpaths jsonallpathswithtypes jsonallvalues jsonarraylength jsondynamicpaths
    jsondynamicpathswithtypes jsonextract jsonextractarrayraw jsonextractarrayrawcaseinsensitive
    jsonextractbool jsonextractboolcaseinsensitive jsonextractcaseinsensitive jsonextractfloat
    jsonextractfloatcaseinsensitive jsonextractint jsonextractintcaseinsensitive jsonextractkeys
    jsonextractkeysandvalues jsonextractkeysandvaluescaseinsensitive jsonextractkeysandvaluesraw
    jsonextractkeysandvaluesrawcaseinsensitive jsonextractkeyscaseinsensitive jsonextractraw
    jsonextractrawcaseinsensitive jsonextractstring jsonextractstringcaseinsensitive jsonextractuint
    jsonextractuintcaseinsensitive jsonhas jsonkey jsonlength jsonmergepatch jsonremove
    jsonshareddatapaths jsonshareddatapathswithtypes jsontype jumpconsistenthash kafkamurmurhash
    keccak256 kostikconsistenthash kqlbin kqlbinat kqldatetimebinat kqldivide kqlmultiply
    kqlparametercast kqlrangecount kqltotimespan l1distance l1norm l1normalize l2distance
    l2distancetransposed l2distancetransposedquantized l2norm l2normalize l2squareddistance
    l2squarednorm last_day last_day_of_month lcase least leftpad leftpadutf8 leftutf8
    lengthcartesian lengthspherical lengthspheroid lengthutf8 less lessorequals levenshtein_distance
    levenshteindistance levenshteindistanceutf8 levenshteinratio levenshteinratioutf8 lgamma
    linfdistance linfnorm linfnormalize localtime localtimestamp locate log1p log2
    lowcardinalityindices lowcardinalitykeys lowerutf8 lpdistance lpnorm lpnormalize macnumtostring
    macstringtonum macstringtooui makedate makedate32 makedatetime makedatetime64 map
    map_from_arrays map_keys map_values mapadd mapall mapapply mapconcat mapcontains mapcontainskey
    mapcontainskeylike mapcontainskeyvalue mapcontainsvalue mapcontainsvaluelike mapentries
    mapexists mapextractkeylike mapextractvaluelike mapfilter mapfromarrays mapfromstring mapkeys
    mappartialreversesort mappartialsort mappopulateseries mapremove mapreversesort mapsort
    mapsubtract mapupdate mapvalues match matchcaseinsensitive matchphrase materialize max2 md4
    mergetreepartinfo metrohash64 mgrstogeo microsecond mid midpoint millisecond min2
    minsamplesizecontinous minsamplesizecontinuous minsamplesizeconversion minus minute mismatches
    modornull modulo modulolegacy moduloornull moduloorzero month monthname mortondecode
    mortonencode multifuzzymatchallindices multifuzzymatchany multifuzzymatchanyindex multiif
    multimatchallindices multimatchany multimatchanyindex multiply multiplydecimal
    multisearchallpositions multisearchallpositionscaseinsensitive
    multisearchallpositionscaseinsensitiveutf8 multisearchallpositionsutf8 multisearchany
    multisearchanycaseinsensitive multisearchanycaseinsensitiveutf8 multisearchanyutf8
    multisearchfirstindex multisearchfirstindexcaseinsensitive
    multisearchfirstindexcaseinsensitiveutf8 multisearchfirstindexutf8 multisearchfirstposition
    multisearchfirstpositioncaseinsensitive multisearchfirstpositioncaseinsensitiveutf8
    multisearchfirstpositionutf8 murmurhash2_32 murmurhash2_64 murmurhash3_128 murmurhash3_32
    murmurhash3_64 mvtboundingbox mvtboundingboxmercator mvtencodegeom naivebayesngrams nanosecond
    natural_sort_key naturalsortkey negate neighbor nested netloc ngramdistance
    ngramdistancecaseinsensitive ngramdistancecaseinsensitiveutf8 ngramdistanceutf8 ngramminhash
    ngramminhasharg ngramminhashargcaseinsensitive ngramminhashargcaseinsensitiveutf8
    ngramminhashargutf8 ngramminhashcaseinsensitive ngramminhashcaseinsensitiveutf8 ngramminhashutf8
    ngrams ngramsearch ngramsearchcaseinsensitive ngramsearchcaseinsensitiveutf8 ngramsearchutf8
    ngramsimhash ngramsimhashcaseinsensitive ngramsimhashcaseinsensitiveutf8 ngramsimhashutf8
    normalizedqueryhash normalizedqueryhashkeepnames normalizedqueryhashunordered normalizel1
    normalizel2 normalizelinf normalizelp normalizequery normalizequerykeepnames normalizeutf8nfc
    normalizeutf8nfd normalizeutf8nfkc normalizeutf8nfkccasefold normalizeutf8nfkd norml1 norml2
    norml2squared normlinf normlp not notempty notequals nothas notilike notin notinignoreset
    notmatch notmatchcaseinsensitive notnullin notnullinignoreset notsimilarto now64 nowinblock
    nowinblock64 nullif nullin nullinignoreset numericindexedvectorallvaluesum
    numericindexedvectorbuild numericindexedvectorcardinality numericindexedvectorgetvalue
    numericindexedvectorpointwiseadd numericindexedvectorpointwisedivide
    numericindexedvectorpointwiseequal numericindexedvectorpointwisegreater
    numericindexedvectorpointwisegreaterequal numericindexedvectorpointwiseless
    numericindexedvectorpointwiselessequal numericindexedvectorpointwisemultiply
    numericindexedvectorpointwisenotequal numericindexedvectorpointwisesubtract
    numericindexedvectorshortdebugstring numericindexedvectortomap obfuscatequery
    obfuscatequerywithseed or overlayutf8 parsedatetime parsedatetime32besteffort
    parsedatetime32besteffortornull parsedatetime32besteffortorzero parsedatetime64
    parsedatetime64besteffort parsedatetime64besteffortornull parsedatetime64besteffortorzero
    parsedatetime64besteffortus parsedatetime64besteffortusornull parsedatetime64besteffortusorzero
    parsedatetime64injodasyntax parsedatetime64injodasyntaxornull parsedatetime64injodasyntaxorzero
    parsedatetime64ornull parsedatetime64orzero parsedatetimebesteffort
    parsedatetimebesteffortornull parsedatetimebesteffortorzero parsedatetimebesteffortus
    parsedatetimebesteffortusornull parsedatetimebesteffortusorzero parsedatetimeinjodasyntax
    parsedatetimeinjodasyntaxornull parsedatetimeinjodasyntaxorzero parsedatetimeornull
    parsedatetimeorzero parseiso8601duration parsequerytojson parsereadablesize
    parsereadablesizeornull parsereadablesizeorzero parsetimedelta partitionid pathfull
    perimetercartesian perimeterspherical pggetuserbyid pgtableisvisible plus pmod pmodornull
    pointinellipses pointinpolygon polygonareacartesian polygonareaspherical
    polygonconvexhullcartesian polygonperimetercartesian polygonperimeterspherical
    polygonsdistancecartesian polygonsdistancespherical polygonsequalscartesian
    polygonsintersectcartesian polygonsintersectioncartesian polygonsintersectionspherical
    polygonsintersectspherical polygonssymdifferencecartesian polygonssymdifferencespherical
    polygonsunioncartesian polygonsunionspherical polygonswithincartesian polygonswithinspherical
    port portrfc positioncaseinsensitive positioncaseinsensitiveutf8 positionutf8 positive_modulo
    positive_modulo_or_null positivemodulo positivemoduloornull prettyprintjson printf
    proportionsztest protocol quantizebfloat16toint8 quarter query_id queryid querystring
    querystringandfragment rand rand32 rand64 randbernoulli randbinomial randcanonical
    randchisquared randconstant randexponential randfisherf randlognormal randnegativebinomial
    randnormal randomfixedstring randomhadamardtransform randomprintableascii randomstring
    randomstringutf8 randpoisson randstudentt randuniform range readwkb readwkblinestring
    readwkbmultilinestring readwkbmultipoint readwkbmultipolygon readwkbpoint readwkbpolygon readwkt
    readwktlinestring readwktmultilinestring readwktmultipoint readwktmultipolygon readwktpoint
    readwktpolygon readwktring regexp_extract regexpextract regexpinstr regexpposition
    regexpquotemeta reinterpret reinterpretasbfloat16 reinterpretasdate reinterpretasdatetime
    reinterpretasfixedstring reinterpretasfloat32 reinterpretasfloat64 reinterpretasint128
    reinterpretasint16 reinterpretasint256 reinterpretasint32 reinterpretasint64 reinterpretasint8
    reinterpretasstring reinterpretasuint128 reinterpretasuint16 reinterpretasuint256
    reinterpretasuint32 reinterpretasuint64 reinterpretasuint8 reinterpretasuuid removeaccentsutf8
    removediacriticsutf8 replaceall replaceone replaceregexpall replaceregexpone replicate
    reversebyseparator reverseutf8 rightpad rightpadutf8 rightutf8 ripemd160 roundage roundbankers
    rounddown roundduration roundtoexp2 rownumberinallblocks rownumberinblock runningaccumulate
    runningconcurrency runningdifference runningdifferencestartingwithfirstvalue scalarproduct
    scalarproducttransposed schema second seriesdecomposestl seriesoutliersdetecttukey sha1
    sha512_256 sigmoid similarto simplejsonextractbool simplejsonextractfloat simplejsonextractint
    simplejsonextractraw simplejsonextractstring simplejsonextractuint simplejsonhas siphash128
    siphash128keyed siphash128reference siphash128referencekeyed siphash64 siphash64keyed slice
    snowflakeidtodatetime snowflakeidtodatetime64 soundex space sparsegrams sparsegramshashes
    sparsegramshashesutf8 sparsegramsutf8 splitbyalpha splitbychar splitbynonalpha splitbyregexp
    splitbystring splitbywhitespace sqid sqiddecode sqidencode sqr st_asmvtgeom st_length
    st_linefromwkb st_mlinefromwkb st_mpointfromwkb st_mpolyfromwkb st_pointfromwkb st_polyfromwkb
    startswith startswithcaseinsensitive startswithcaseinsensitiveutf8 startswithutf8 str_to_date
    str_to_map stringbytesentropy stringbytesuniq stringjaccardindex stringjaccardindexutf8
    stringsimilarityratio stringsimilarityratioutf8 stringtoh3 structuretocapnprotoschema
    structuretoprotobufschema subbitmap subdate substring_index substringindex substringindexutf8
    substringutf8 subtractdays subtracthours subtractinterval subtractmicroseconds
    subtractmilliseconds subtractminutes subtractmonths subtractnanoseconds subtractquarters
    subtractseconds subtracttupleofintervals subtractweeks subtractyears svg tgamma throwif
    time_bucket timediff timeseriescopytag timeseriescopytags timeseriesextracttag
    timeseriesfromgrid timeseriesgrouptosamplingkey timeseriesgrouptotags timeseriesidtogroup
    timeseriesidtotags timeseriesidtotagsgroup timeseriesjointags timeseriesmetrictypetosuffixes
    timeseriesprometheusvaluetostring timeseriesrange timeseriesremovealltagsexcept
    timeseriesremovetag timeseriesremovetags timeseriesreplacetag timeseriesslicesortedarray
    timeseriesstoretags timeseriestagsgrouptotags timeseriestagstogroup timeseriestagstomap
    timeseriesthrowduplicateseriesif timeslot timeslots timestamp_diff timestampdiff timezoneof
    timezoneoffset to_base32 to_base64 to_base64url to_days to_unixtime to_utc_timestamp tobfloat16
    tobfloat16ornull tobfloat16orzero tobool tocolumntypename todate todate32 todate32ordefault
    todate32ornull todate32orzero todateordefault todateornull todateorzero todatetime todatetime32
    todatetime64 todatetime64ordefault todatetime64ornull todatetime64orzero todatetimeordefault
    todatetimeornull todatetimeorzero today todayofmonth todayofweek todayofyear todaysinmonth
    todayssinceyearzero todecimal128 todecimal128ordefault todecimal128ornull todecimal128orzero
    todecimal256 todecimal256ordefault todecimal256ornull todecimal256orzero todecimal32
    todecimal32ordefault todecimal32ornull todecimal32orzero todecimal64 todecimal64ordefault
    todecimal64ornull todecimal64orzero todecimalstring tofixedstring tofloat32 tofloat32ordefault
    tofloat32ornull tofloat32orzero tofloat64 tofloat64ordefault tofloat64ornull tofloat64orzero
    tohour toint128 toint128ordefault toint128ornull toint128orzero toint16 toint16ordefault
    toint16ornull toint16orzero toint256 toint256ordefault toint256ornull toint256orzero toint32
    toint32ordefault toint32ornull toint32orzero toint64 toint64ordefault toint64ornull
    toint64orzero toint8 toint8ordefault toint8ornull toint8orzero tointerval tointervalday
    tointervalhour tointervalmicrosecond tointervalmillisecond tointervalminute tointervalmonth
    tointervalnanosecond tointervalquarter tointervalsecond tointervalweek tointervalyear toipv4
    toipv4ordefault toipv4ornull toipv4orzero toipv6 toipv6ordefault toipv6ornull toipv6orzero
    toisoweek toisoyear tojsonstring tokenizequery tokens tokensforlikepattern tolastdayofmonth
    tolastdayofweek tolowcardinality tomicrosecond tomillisecond tominute tomodifiedjulianday
    tomodifiedjuliandayornull tomonday tomonth tomonthnumsinceepoch tonanosecond tonullable
    topleveldomain topleveldomainrfc toquarter torelativedaynum torelativehournum
    torelativeminutenum torelativemonthnum torelativequarternum torelativesecondnum
    torelativeweeknum torelativeyearnum tosecond tostartofday tostartoffifteenminutes
    tostartoffiveminute tostartoffiveminutes tostartofhour tostartofinterval tostartofisoyear
    tostartofmicrosecond tostartofmillisecond tostartofminute tostartofmonth tostartofnanosecond
    tostartofquarter tostartofsecond tostartoftenminutes tostartofweek tostartofyear tostring
    tostringcuttozero totime totime64 totime64ornull totime64orzero totimeornull totimeorzero
    totimewithfixeddate totimezone totypename touint128 touint128ordefault touint128ornull
    touint128orzero touint16 touint16ordefault touint16ornull touint16orzero touint256
    touint256ordefault touint256ornull touint256orzero touint32 touint32ordefault touint32ornull
    touint32orzero touint64 touint64ordefault touint64ornull touint64orzero touint8 touint8ordefault
    touint8ornull touint8orzero tounixtimestamp tounixtimestamp64micro tounixtimestamp64milli
    tounixtimestamp64nano tounixtimestamp64second toutctimestamp touuid touuidordefault touuidornull
    touuidorzero tovalidutf8 toweek toyear toyearnumsinceepoch toyearweek toyyyymm toyyyymmdd
    toyyyymmddhhmmss transform translateutf8 trim trimboth trimleft trimright truncate
    trybase32decode trybase58decode trybase64decode trybase64urldecode trydecrypt tumble tumbleend
    tumblestart tuple tupleconcat tupledivide tupledividebynumber tupleelement tuplehammingdistance
    tupleintdiv tupleintdivbynumber tupleintdivorzero tupleintdivorzerobynumber tupleminus
    tuplemodulo tuplemodulobynumber tuplemultiply tuplemultiplybynumber tuplenames tuplenegate
    tupleplus tuplepositivemodulobynumber tupletonamevaluepairs ucase ulidstringtodatetime unbin
    unhex upperutf8 url_decode url_encode url_extract_host url_extract_protocol urlhash urlhierarchy
    urlpathhierarchy user utc_timestamp utctimestamp utmtogeo uuid uuidnumtostring uuidstringtonum
    uuidtonum uuidv7todatetime validatenestedarraysizes variantelement varianttype vectordifference
    vectorsum visiblewidth visitparamextractbool visitparamextractfloat visitparamextractint
    visitparamextractraw visitparamextractstring visitparamextractuint visitparamhas week
    week_of_year widthbucket wkb wkt wordshingleminhash wordshingleminhasharg
    wordshingleminhashargcaseinsensitive wordshingleminhashargcaseinsensitiveutf8
    wordshingleminhashargutf8 wordshingleminhashcaseinsensitive
    wordshingleminhashcaseinsensitiveutf8 wordshingleminhashutf8 wordshinglesimhash
    wordshinglesimhashcaseinsensitive wordshinglesimhashcaseinsensitiveutf8 wordshinglesimhashutf8
    wyhash64 xor xxh3 xxh3_128 xxhash32 xxhash64 xxhash64spark yandexconsistenthash year
    year_of_week yearweek yesterday yyyymmddhhmmsstodatetime yyyymmddhhmmsstodatetime64
    yyyymmddtodate yyyymmddtodate32 zip
    """.split()
)

#: ClickHouse's aggregates, each also called with any of the combinators after its name.
CLICKHOUSE_AGGREGATES = frozenset(
    """
    aggthrow analysisofvariance anova any any_respect_nulls any_value any_value_respect_nulls
    anyheavy anylast anylast_respect_nulls anylastrespectnulls anyrespectnulls
    anyvaluerespectnulls approx_top_count approx_top_k approx_top_sum arbitrary argandmax
    argandmin argmax argmin array_agg array_concat_agg avg avgweighted bit_and bit_or bit_xor
    bitwise_and_agg bitwise_or_agg bitwise_xor_agg bool_and bool_or boundingratio
    categoricalinformationvalue contingency corr corrmatrix corrstable count covar_pop
    covar_samp covarpop covarpopmatrix covarpopstable covarsamp covarsampmatrix covarsampstable
    cramersv cramersvbiascorrected cume_dist deltasum deltasumtimestamp dense_rank denserank
    distinctdynamictypes distinctjsonpaths distinctjsonpathsandtypes entropy
    estimatecompressionratio exponentialmovingaverage exponentialtimedecayedavg
    exponentialtimedecayedcount exponentialtimedecayedmax exponentialtimedecayedsum first_value
    first_value_respect_nulls firstvaluerespectnulls flamegraph gini group_concat grouparray
    grouparrayinsertat grouparrayintersect grouparraylast grouparraymovingavg
    grouparraymovingsum grouparraysample grouparraysorted groupbitand groupbitmap groupbitmapand
    groupbitmapor groupbitmapxor groupbitor groupbitxor groupconcat groupformat
    groupnumericindexedvector groupuniqarray hierarchicalkmeans histogram intervallengthsum
    kolmogorovsmirnovtest kurtpop kurtsamp lag laginframe largesttrianglethreebuckets last_value
    last_value_respect_nulls lastvaluerespectnulls lead leadinframe lttb mannwhitneyutest max
    max_by maxintersections maxintersectionsposition maxmappedarrays meanztest median
    medianbfloat16 medianbfloat16weighted mediandd mediandeterministic medianexact
    medianexacthigh medianexactlow medianexactweighted medianexactweightedinterpolated mediangk
    medianinterpolatedweighted mediantdigest mediantdigestweighted mediantiming
    mediantimingweighted mergedjsonpatch min min_by minmappedarrays mvtencode
    nonnegativederivative nothing nothingnull nothinguint64 nth_value ntile percent_rank
    percentrank quantile quantilebfloat16 quantilebfloat16weighted quantiledd
    quantiledeterministic quantileexact quantileexactexclusive quantileexacthigh
    quantileexactinclusive quantileexactlow quantileexactweighted
    quantileexactweightedinterpolated quantilegk quantileinterpolatedweighted
    quantileprometheushistogram quantiles quantilesbfloat16 quantilesbfloat16weighted
    quantilesdd quantilesdeterministic quantilesexact quantilesexactexclusive quantilesexacthigh
    quantilesexactinclusive quantilesexactlow quantilesexactweighted
    quantilesexactweightedinterpolated quantilesgk quantilesinterpolatedweighted
    quantilesprometheushistogram quantilestdigest quantilestdigestweighted quantilestiming
    quantilestimingweighted quantiletdigest quantiletdigestweighted quantiletiming
    quantiletimingweighted rank rankcorr regr_avgx regr_avgy regr_count regr_intercept regr_r2
    regr_slope regr_sxx regr_sxy regr_syy regravgx regravgy regrcount regrintercept regrr2
    regrslope regrsxx regrsxy regrsyy retention row_number sequencecount sequencematch
    sequencematchevents sequencenextnode simplelinearregression singlevalueornull skewpop
    skewsamp sparkbar st_asmvt std stddev stddev_pop stddev_samp stddevpop stddevpopstable
    stddevsamp stddevsampstable stochasticlinearregression stochasticlogisticregression
    string_agg studentttest studentttestonesample sum sumcount sumkahan summapfiltered
    summapfilteredwithoverflow summappedarrays summapwithoverflow sumwithoverflow theilsu
    timeseriesavgtogrid timeseriesbottomkmasks timeserieschangestogrid timeseriescounttogrid
    timeseriesdeltatogrid timeseriesderivtogrid timeseriesfirsttogrid timeseriesgrouparray
    timeseriesincreasetogrid timeseriesinstantdeltatogrid timeseriesinstantratetogrid
    timeserieslasttogrid timeserieslasttwosamples timeserieslimitkmasks
    timeserieslinearregressiontogrid timeseriesmadtogrid timeseriesmaxtogrid timeseriesmintogrid
    timeseriespredictlineartogrid timeseriespresenttogrid timeseriesquantiletogrid
    timeseriesratetogrid timeseriesresampletogridwithstaleness timeseriesresetstogrid
    timeseriesstddevtogrid timeseriesstdvartogrid timeseriessumtogrid
    timeseriestimestampoffirsttogrid timeseriestimestampoflasttogrid
    timeseriestimestampofmaxtogrid timeseriestimestampofmintogrid timeseriestopkmasks topk
    topkweighted uniq uniqcombined uniqcombined64 uniqexact uniqhll12 uniqupto var_pop var_samp
    varpop varpopstable varsamp varsampstable welchttest windowfunnel
    """.split()
)

#: What a ClickHouse aggregate's name may end in (``sumIf``, ``uniqExactMergeState``).
CLICKHOUSE_COMBINATORS = (
    "argmax",
    "argmin",
    "array",
    "distinct",
    "foreach",
    "if",
    "map",
    "merge",
    "null",
    "ordefault",
    "ornull",
    "resample",
    "simplestate",
    "state",
    "tuple",
)

#: Trino's functions, those of the plugins its server ships with included.
TRINO = frozenset(
    """
    all_match any_match approx_distinct approx_most_frequent approx_percentile approx_set
    arbitrary array_distinct array_except array_first array_histogram array_intersect array_join
    array_last array_max array_min array_sort array_union arrays_overlap at_timezone bar
    beta_cdf bing_tile bing_tile_at bing_tile_coordinates bing_tile_polygon bing_tile_quadkey
    bing_tile_zoom_level bing_tiles_around bitwise_and bitwise_and_agg bitwise_left_shift
    bitwise_not bitwise_or bitwise_or_agg bitwise_right_shift bitwise_right_shift_arithmetic
    bitwise_xor cast char2hexint checksum classify codepoint color combinations contains
    contains_sequence convex_hull_agg cosine_distance cosine_similarity count_if crc32
    current_date current_groups current_time current_timestamp current_timezone date_diff
    date_format day day_of_month day_of_week day_of_year dow doy e element_at empty_approx_set
    features filter flatten format_datetime format_number from_base from_base32 from_base64
    from_base64url from_big_endian_32 from_big_endian_64 from_encoded_polyline from_hex
    from_ieee754_32 from_ieee754_64 from_iso8601_date from_iso8601_timestamp
    from_iso8601_timestamp_nanos from_unixtime from_unixtime_nanos from_utf8 geometric_mean
    geometry_from_hadoop_shape geometry_invalid_reason geometry_nearest_points
    geometry_to_bing_tiles geometry_union geometry_union_agg great_circle_distance greatest
    hamming_distance hash_counts histogram hmac_md5 hmac_sha1 hmac_sha256 hmac_sha512 hour
    human_readable_seconds index infinity intersection_cardinality inverse_beta_cdf
    inverse_normal_cdf is_finite is_infinite is_json_scalar is_nan jaccard_index
    json_array_contains json_array_get json_extract json_extract_scalar json_format json_parse
    json_size kurtosis last_day_of_month learn_classifier learn_libsvm_classifier
    learn_libsvm_regressor learn_regressor least levenshtein_distance line_interpolate_point
    line_interpolate_points line_locate_point listagg localtime localtimestamp log2 luhn_check
    make_set_digest map map_agg map_concat map_entries map_filter map_from_entries map_keys
    map_union map_values map_zip_with max_by merge merge_set_digest millisecond min_by minute
    month multimap_agg multimap_from_entries murmur3 nan ngrams none_match normal_cdf
    numeric_histogram parse_data_size parse_datetime parse_duration qdigest_agg quarter rand
    reduce reduce_agg regexp_extract regexp_extract_all regexp_position regexp_split regress
    render rgb second sequence sha1 shuffle simplify_geometry skewness slice soundex split
    split_to_map split_to_multimap spooky_hash_v2_32 spooky_hash_v2_64 st_area st_asbinary
    st_astext st_boundary st_buffer st_centroid st_contains st_convexhull st_coorddim st_crosses
    st_difference st_dimension st_disjoint st_distance st_endpoint st_envelope st_envelopeaspts
    st_equals st_exteriorring st_geometries st_geometryfromtext st_geometryn st_geometrytype
    st_geomfrombinary st_interiorringn st_interiorrings st_intersection st_intersects
    st_isclosed st_isempty st_isring st_issimple st_isvalid st_length st_linefromtext
    st_linestring st_multipoint st_numgeometries st_numpoints st_overlaps st_point st_pointn
    st_points st_polygon st_relate st_startpoint st_symdifference st_touches st_union st_within
    st_x st_xmax st_xmin st_y st_ymax st_ymin tdigest_agg theta_sketch_cardinality
    theta_sketch_union timezone_hour timezone_minute to_base to_base32 to_base64 to_base64url
    to_big_endian_32 to_big_endian_64 to_encoded_polyline to_geometry to_ieee754_32
    to_ieee754_64 to_iso8601 to_milliseconds to_spherical_geography to_unixtime to_utf8
    transform transform_keys transform_values trim truncate try_cast typeof url_decode
    url_encode url_extract_fragment url_extract_host url_extract_parameter url_extract_path
    url_extract_port url_extract_protocol url_extract_query uuid value_at_quantile
    values_at_quantiles week week_of_year wilson_interval_lower wilson_interval_upper
    with_timezone word_stem xxhash64 year year_of_week yow zip zip_with
    """.split()
)

#: What reads, compares and makes a value of the ``geometry`` and ``geography`` subtypes, which
#: Provisa declares (REQ-2171): PostGIS's functions of one. ``st_estimatedextent`` is not among them:
#: it is given a table's name and reads that table's statistics, past any row rule.
GEOMETRY = frozenset(
    """
    st_3dclosestpoint st_3ddfullywithin st_3ddistance st_3ddwithin st_3dextent st_3dintersects
    st_3dlength st_3dlineinterpolatepoint st_3dlongestline st_3dmakebox st_3dmaxdistance
    st_3dperimeter st_3dshortestline st_addmeasure st_addpoint st_affine st_angle st_area
    st_asbinary st_asencodedpolyline st_asewkb st_asewkt st_asflatgeobuf st_asgeobuf
    st_asgeojson st_asgml st_ashexewkb st_askml st_aslatlontext st_asmarc21 st_asmvt
    st_asmvtgeom st_assvg st_astext st_astwkb st_asx3d st_azimuth st_bdmpolyfromtext
    st_bdpolyfromtext st_boundary st_boundingdiagonal st_box2dfromgeohash st_buffer st_buildarea
    st_centroid st_chaikinsmoothing st_clipbybox2d st_closestpoint st_closestpointofapproach
    st_clusterdbscan st_clusterintersecting st_clusterintersectingwin st_clusterkmeans
    st_clusterwithin st_clusterwithinwin st_collect st_collectionextract st_collectionhomogenize
    st_concavehull st_contains st_containsproperly st_convexhull st_coorddim
    st_coverageinvalidedges st_coveragesimplify st_coverageunion st_coveredby st_covers
    st_cpawithin st_crosses st_curven st_curvetoline st_delaunaytriangles st_dfullywithin
    st_difference st_dimension st_disjoint st_distance st_distancecpa st_distancesphere
    st_distancespheroid st_dump st_dumppoints st_dumprings st_dumpsegments st_dwithin
    st_endpoint st_envelope st_equals st_expand st_extent st_exteriorring st_filterbym
    st_flipcoordinates st_force2d st_force3d st_force3dm st_force3dz st_force4d
    st_forcecollection st_forcecurve st_forcepolygonccw st_forcepolygoncw st_forcerhr
    st_forcesfs st_frechetdistance st_fromflatgeobuf st_fromflatgeobuftotable st_generatepoints
    st_geogfromtext st_geogfromwkb st_geographyfromtext st_geohash st_geomcollfromtext
    st_geometricmedian st_geometryfromtext st_geometryn st_geometrytype st_geomfromewkb
    st_geomfromewkt st_geomfromgeohash st_geomfromgeojson st_geomfromgml st_geomfromkml
    st_geomfrommarc21 st_geomfromtext st_geomfromtwkb st_geomfromwkb st_gmltosql st_hasarc
    st_hasm st_hasz st_hausdorffdistance st_hexagon st_hexagongrid st_interiorringn
    st_interpolatepoint st_intersection st_intersects st_inversetransformpipeline st_isclosed
    st_iscollection st_isempty st_ispolygonccw st_ispolygoncw st_isring st_issimple st_isvalid
    st_isvaliddetail st_isvalidreason st_isvalidtrajectory st_largestemptycircle st_length
    st_length2d st_lengthspheroid st_letters st_linecrossingdirection st_lineextend
    st_linefromencodedpolyline st_linefrommultipoint st_linefromtext st_linefromwkb
    st_lineinterpolatepoint st_lineinterpolatepoints st_linelocatepoint st_linemerge
    st_linestringfromwkb st_linesubstring st_linetocurve st_locatealong st_locatebetween
    st_locatebetweenelevations st_longestline st_m st_makebox2d st_makeenvelope st_makeline
    st_makepoint st_makepointm st_makepolygon st_makevalid st_maxdistance
    st_maximuminscribedcircle st_memsize st_memunion st_minimumboundingcircle
    st_minimumboundingradius st_minimumclearance st_minimumclearanceline st_mlinefromtext
    st_mpointfromtext st_mpolyfromtext st_multi st_ndims st_node st_normalize st_npoints
    st_nrings st_numcurves st_numgeometries st_numinteriorring st_numinteriorrings st_numpatches
    st_numpoints st_offsetcurve st_orderingequals st_orientedenvelope st_overlaps st_patchn
    st_perimeter st_perimeter2d st_point st_pointfromgeohash st_pointfromtext st_pointfromwkb
    st_pointinsidecircle st_pointm st_pointn st_pointonsurface st_points st_pointz st_pointzm
    st_polygon st_polygonfromtext st_polygonize st_project st_quantizecoordinates
    st_reduceprecision st_relate st_relatematch st_removeirrelevantpointsforview st_removepoint
    st_removerepeatedpoints st_removesmallparts st_reverse st_rotate st_rotatex st_rotatey
    st_rotatez st_scale st_scroll st_segmentize st_seteffectivearea st_setpoint st_setsrid
    st_sharedpaths st_shiftlongitude st_shortestline st_simplify st_simplifypolygonhull
    st_simplifypreservetopology st_simplifyvw st_snap st_snaptogrid st_split st_square
    st_squaregrid st_srid st_startpoint st_subdivide st_summary st_swapordinates
    st_symdifference st_tileenvelope st_touches st_transform st_transformpipeline st_translate
    st_transscale st_triangulatepolygon st_unaryunion st_union st_voronoilines
    st_voronoipolygons st_within st_wkbtosql st_wkttosql st_wrapx st_x st_xmax st_xmin st_y
    st_ymax st_ymin st_z st_zmax st_zmflag st_zmin
    """.split()
)

#: The types DuckDB ships, by each name of one word it reads (``duckdb_types()``).
DUCKDB_TYPES = frozenset(
    """
    array bigint bignum binary bit bitstring blob bool boolean bpchar bytea char date datetime
    dec decimal double enum float float4 float8 geometry guid hugeint int int1 int128 int16 int2
    int32 int4 int64 int8 integer integral interval json list logical long map null numeric
    nvarchar oid parquet_variant real row short signed smallint string struct text time time_ns
    timestamp timestamp_ms timestamp_ns timestamp_s timestamp_us timestamptz timestamptz_ns
    timetz tinyint tuple type ubigint uhugeint uint128 uint16 uint32 uint64 uint8 uinteger union
    usmallint utinyint uuid varbinary varchar variant varint
    """.split()
)

#: The types ClickHouse ships, by each name of one word it reads (``system.data_type_families``).
CLICKHOUSE_TYPES = frozenset(
    """
    aggregatefunction array bfloat16 bigint binary bit blob bool boolean byte bytea char
    character clob date date32 datetime datetime32 datetime64 dec decimal decimal128 decimal256
    decimal32 decimal64 double dynamic enum enum16 enum8 fixed fixedstring float float32 float64
    geometry inet4 inet6 int int1 int128 int16 int256 int32 int64 int8 integer intervalday
    intervalhour intervalmicrosecond intervalmillisecond intervalminute intervalmonth
    intervalnanosecond intervalquarter intervalsecond intervalweek intervalyear ipv4 ipv6 json
    linestring longblob longtext lowcardinality map mediumblob mediumint mediumtext
    multilinestring multipoint multipolygon nchar nested nothing nullable numeric nvarchar point
    polygon qbit real ring set signed simpleaggregatefunction single smallint string text time
    time64 timestamp tinyblob tinyint tinytext tuple uint128 uint16 uint256 uint32 uint64 uint8
    unsigned uuid varbinary varchar varchar2 variant year
    """.split()
)
