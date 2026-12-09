# Copyright (c) 2026 Kenneth Stott
# Canary: 868de5c1-e670-4e7e-83ee-7f7bd39cf2fe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse's rows of exp, ln and tanh of a double (REQ-2236; REQ-2171), each refused by name on
the base, answered on the embedded engine (chdb) against the embedded PostgreSQL 16.11's answer:
float.c's dexp (22003 where a finite power overflows or underflows), dlog1 (2201E of a negative or
zero) and tanh (ClickHouse's own tanh answers 0 below 1e-90: sinh / cosh, within the measure's
tolerance)."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import math

import pytest

from provisa.core.pg_error import from_engine
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.transpiler.function_macros import FunctionRefused, RowRefused
from provisa.transpiler.transpile import transpile
from tests.bound_statements import ch  # noqa: E402

ANSWERED = [
    ('SELECT pg_catalog."exp"(NULL::double precision) AS v', None),
    ('SELECT pg_catalog."exp"(0.5::double precision) AS v', "1.6487212707001282"),
    ('SELECT pg_catalog."exp"((-2.25)::double precision) AS v', "0.10539922456186433"),
    ('SELECT pg_catalog."exp"(100::double precision) AS v', "2.6881171418161356e+43"),
    ("SELECT pg_catalog.\"exp\"('NaN'::double precision) AS v", "NaN"),
    ("SELECT pg_catalog.\"exp\"('-Infinity'::double precision) AS v", "0"),
    ("SELECT pg_catalog.\"exp\"('-0'::double precision) AS v", "1"),
    ('SELECT pg_catalog."ln"(NULL::double precision) AS v', None),
    ('SELECT pg_catalog."ln"(0.5::double precision) AS v', "-0.6931471805599453"),
    ('SELECT pg_catalog."ln"(100::double precision) AS v', "4.605170185988092"),
    ("SELECT pg_catalog.\"ln\"('NaN'::double precision) AS v", "NaN"),
    (
        "SELECT pg_catalog.\"ln\"('1.7976931348623157e+308'::double precision) AS v",
        "709.782712893384",
    ),
    ('SELECT pg_catalog."tanh"(NULL::double precision) AS v', None),
    ('SELECT pg_catalog."tanh"(0.5::double precision) AS v', "0.46211715726000974"),
    ('SELECT pg_catalog."tanh"((-2.25)::double precision) AS v', "-0.9780261147388136"),
    ('SELECT pg_catalog."tanh"(100::double precision) AS v', "1"),
    ("SELECT pg_catalog.\"tanh\"('NaN'::double precision) AS v", "NaN"),
    ("SELECT pg_catalog.\"tanh\"('-Infinity'::double precision) AS v", "-1"),
    ("SELECT pg_catalog.\"tanh\"('-0'::double precision) AS v", "-0"),
    ("SELECT pg_catalog.\"tanh\"('1.7976931348623157e+308'::double precision) AS v", "1"),
    ("SELECT pg_catalog.exp('0'::double precision)", "1"),
    ("SELECT pg_catalog.exp('-0.0'::double precision)", "1"),
    ("SELECT pg_catalog.exp('1'::double precision)", "2.718281828459045"),
    ("SELECT pg_catalog.exp('-1'::double precision)", "0.36787944117144233"),
    ("SELECT pg_catalog.exp('0.5'::double precision)", "1.6487212707001282"),
    ("SELECT pg_catalog.exp('709.78'::double precision)", "1.7928227943945155e+308"),
    ("SELECT pg_catalog.exp('-745.1'::double precision)", "5e-324"),
    ("SELECT pg_catalog.exp('-708.5'::double precision)", "2.006132305331306e-308"),
    ("SELECT pg_catalog.exp('1e-300'::double precision)", "1"),
    ("SELECT pg_catalog.exp('NaN'::double precision)", "NaN"),
    ("SELECT pg_catalog.exp('Infinity'::double precision)", "Infinity"),
    ("SELECT pg_catalog.exp('-Infinity'::double precision)", "0"),
    ("SELECT pg_catalog.exp('2'::double precision)", "7.38905609893065"),
    ("SELECT pg_catalog.exp('10'::double precision)", "22026.465794806718"),
    ("SELECT pg_catalog.exp('100'::double precision)", "2.6881171418161356e+43"),
    ("SELECT pg_catalog.exp('-20'::double precision)", "2.061153622438558e-09"),
    ("SELECT pg_catalog.exp('172.06237284558267'::double precision)", "5.317886574664318e+74"),
    ("SELECT pg_catalog.exp('338.5017849650212'::double precision)", "1.0220151288954941e+147"),
    ("SELECT pg_catalog.exp('413.27099179197535'::double precision)", "3.0290836439489635e+179"),
    ("SELECT pg_catalog.exp('619.4303972878704'::double precision)", "1.035627240342451e+269"),
    ("SELECT pg_catalog.exp('335.85800463590294'::double precision)", "7.265710949500017e+145"),
    ("SELECT pg_catalog.exp('591.2549953315838'::double precision)", "6.008718663741941e+256"),
    ("SELECT pg_catalog.exp('-659.3926804029394'::double precision)", "4.259881258714982e-287"),
    ("SELECT pg_catalog.exp('-48.12828387065247'::double precision)", "1.2535795290832528e-21"),
    ("SELECT pg_catalog.exp('620.6994037976392'::double precision)", "3.6840540220115896e+269"),
    ("SELECT pg_catalog.exp('208.56437439169383'::double precision)", "3.787537312339446e+90"),
    ("SELECT pg_catalog.exp('561.2606884508718'::double precision)", "5.654834558330064e+243"),
    ("SELECT pg_catalog.exp('-541.5116494855979'::double precision)", "6.6754222518980356e-236"),
    ("SELECT pg_catalog.exp('-43.30333310497076'::double precision)", "1.561713571863592e-19"),
    ("SELECT pg_catalog.exp('-354.79803433223753'::double precision)", "8.187880571034635e-155"),
    ("SELECT pg_catalog.exp('61.26520293030262'::double precision)", "4.0470592750774e+26"),
    ("SELECT pg_catalog.exp('103.51766309934112'::double precision)", "9.060451992461203e+44"),
    ("SELECT pg_catalog.exp('-681.6401345755369'::double precision)", "9.277926122967894e-297"),
    ("SELECT pg_catalog.exp('-396.5782793506126'::double precision)", "5.8646437428726465e-173"),
    ("SELECT pg_catalog.exp('-308.7246875844456'::double precision)", "8.367038257668932e-135"),
    ("SELECT pg_catalog.exp('582.8835205319726'::double precision)", "1.3902617023306221e+253"),
    ("SELECT pg_catalog.exp('372.0156322807984'::double precision)", "3.667214231179623e+161"),
    ("SELECT pg_catalog.exp('-476.5541026987465'::double precision)", "1.0843834222300791e-207"),
    ("SELECT pg_catalog.exp('416.00578800368635'::double precision)", "4.666789046055841e+180"),
    ("SELECT pg_catalog.exp('-505.7256142415356'::double precision)", "2.323573302031704e-220"),
    ("SELECT pg_catalog.exp('164.43352865256327'::double precision)", "2.5856761745564365e+71"),
    ("SELECT pg_catalog.exp('-522.6210744296225'::double precision)", "1.0679508085059782e-227"),
    ("SELECT pg_catalog.exp('-697.5151929164515'::double precision)", "1.1830433882056399e-303"),
    ("SELECT pg_catalog.exp('519.966642613995'::double precision)", "6.586332643422289e+225"),
    ("SELECT pg_catalog.exp('-406.76106450683494'::double precision)", "2.217758393517865e-177"),
    ("SELECT pg_catalog.exp('-398.32636308537485'::double precision)", "1.021077051051418e-173"),
    ("SELECT pg_catalog.exp('675.3895523562953'::double precision)", "2.0794846717274252e+293"),
    ("SELECT pg_catalog.exp('521.3708716115227'::double precision)", "2.68220869456304e+226"),
    ("SELECT pg_catalog.exp('-294.9727651543029'::double precision)", "7.851556888925378e-129"),
    ("SELECT pg_catalog.exp('646.0691845301169'::double precision)", "3.839562745604979e+280"),
    ("SELECT pg_catalog.exp('54.91285641913487'::double precision)", "7.052620714287553e+23"),
    ("SELECT pg_catalog.exp('248.96266815082924'::double precision)", "1.3277398124150717e+108"),
    ("SELECT pg_catalog.exp('-413.30867965269005'::double precision)", "3.179223823178904e-180"),
    ("SELECT pg_catalog.exp('617.3664015231986'::double precision)", "1.3146843526309811e+268"),
    ("SELECT pg_catalog.exp('266.8987175496716'::double precision)", "8.177871061875084e+115"),
    ("SELECT pg_catalog.exp('653.1900372440737'::double precision)", "4.751478946575417e+283"),
    ("SELECT pg_catalog.exp('551.2383486070698'::double precision)", "2.510573922761567e+239"),
    ("SELECT pg_catalog.exp('-281.69554300458515'::double precision)", "4.5833191169462205e-123"),
    ("SELECT pg_catalog.exp('-194.33409138866222'::double precision)", "3.9973894710755786e-85"),
    ("SELECT pg_catalog.exp('-467.66152001835616'::double precision)", "7.891916063255686e-204"),
    ("SELECT pg_catalog.exp('-496.0173266430445'::double precision)", "3.823068772393893e-216"),
    ("SELECT pg_catalog.exp('-608.8044012740532'::double precision)", "3.977479667625053e-265"),
    ("SELECT pg_catalog.exp('-278.09725892275253'::double precision)", "1.674538038834327e-121"),
    ("SELECT pg_catalog.exp('144.35399637071612'::double precision)", "4.922027824717674e+62"),
    ("SELECT pg_catalog.exp('-695.2636328759005'::double precision)", "1.1241927339990022e-302"),
    ("SELECT pg_catalog.exp('249.10794936676768'::double precision)", "1.5353514667716736e+108"),
    ("SELECT pg_catalog.exp('-226.94439372098878'::double precision)", "2.749806334613603e-99"),
    ("SELECT pg_catalog.exp('-266.0588957556197'::double precision)", "2.831976935884167e-116"),
    ("SELECT pg_catalog.exp('445.92530450589925'::double precision)", "4.601496414290146e+193"),
    ("SELECT pg_catalog.exp('-26.956738717945427'::double precision)", "1.9626240875161315e-12"),
    ("SELECT pg_catalog.exp('-257.8896518149783'::double precision)", "9.998786077234334e-113"),
    ("SELECT pg_catalog.exp('-26.294259268390647'::double precision)", "3.80669686118323e-12"),
    ("SELECT pg_catalog.exp('286.53678779727295'::double precision)", "2.76277681406802e+124"),
    ("SELECT pg_catalog.exp('-620.198698649894'::double precision)", "4.478447555124802e-270"),
    ("SELECT pg_catalog.exp('665.1393884019294'::double precision)", "7.351332722995341e+288"),
    ("SELECT pg_catalog.exp('-667.988211446191'::double precision)", "7.877815267221986e-291"),
    ("SELECT pg_catalog.exp('6.926617840101637e-290'::double precision)", "1"),
    ("SELECT pg_catalog.exp('5.136715409877825e-81'::double precision)", "1"),
    ("SELECT pg_catalog.exp('2.7991881549480156e-295'::double precision)", "1"),
    ("SELECT pg_catalog.exp('1.0871043144763648e-272'::double precision)", "1"),
    ("SELECT pg_catalog.exp('3.561990613055137e-192'::double precision)", "1"),
    ("SELECT pg_catalog.exp('8.184691374004324e-183'::double precision)", "1"),
    ("SELECT pg_catalog.exp('4.2568449495044804e-94'::double precision)", "1"),
    ("SELECT pg_catalog.exp('7.514897039301321e-88'::double precision)", "1"),
    ("SELECT pg_catalog.exp('6.787681238675097e-236'::double precision)", "1"),
    ("SELECT pg_catalog.exp('9.526820131033326e-279'::double precision)", "1"),
    ("SELECT pg_catalog.exp('5.104092108435876e-246'::double precision)", "1"),
    ("SELECT pg_catalog.exp('2.7817705340008672e-96'::double precision)", "1"),
    ("SELECT pg_catalog.exp('9.456185335012547e-97'::double precision)", "1"),
    ("SELECT pg_catalog.exp('2.95271551290945e-113'::double precision)", "1"),
    ("SELECT pg_catalog.exp('1.202240621870459e-110'::double precision)", "1"),
    ("SELECT pg_catalog.exp('3.0666577014714294e-194'::double precision)", "1"),
    ("SELECT pg_catalog.exp('8.274453740982398e-254'::double precision)", "1"),
    ("SELECT pg_catalog.exp('2.0932773485448465e-211'::double precision)", "1"),
    ("SELECT pg_catalog.exp('8.273297754132808e-204'::double precision)", "1"),
    ("SELECT pg_catalog.exp('1.3530010357957074e-271'::double precision)", "1"),
    ("SELECT pg_catalog.ln('1'::double precision)", "0"),
    ("SELECT pg_catalog.ln('0.5'::double precision)", "-0.6931471805599453"),
    ("SELECT pg_catalog.ln('709.78'::double precision)", "6.564955062864165"),
    ("SELECT pg_catalog.ln('709.79'::double precision)", "6.564969151637525"),
    ("SELECT pg_catalog.ln('1e-300'::double precision)", "-690.7755278982137"),
    ("SELECT pg_catalog.ln('NaN'::double precision)", "NaN"),
    ("SELECT pg_catalog.ln('Infinity'::double precision)", "Infinity"),
    ("SELECT pg_catalog.ln('2'::double precision)", "0.6931471805599453"),
    ("SELECT pg_catalog.ln('10'::double precision)", "2.302585092994046"),
    ("SELECT pg_catalog.ln('100'::double precision)", "4.605170185988092"),
    ("SELECT pg_catalog.ln('172.06237284558267'::double precision)", "5.147857043901217"),
    ("SELECT pg_catalog.ln('338.5017849650212'::double precision)", "5.824529365499494"),
    ("SELECT pg_catalog.ln('413.27099179197535'::double precision)", "6.024103532245804"),
    ("SELECT pg_catalog.ln('619.4303972878704'::double precision)", "6.4288003417109065"),
    ("SELECT pg_catalog.ln('335.85800463590294'::double precision)", "5.8166884653901505"),
    ("SELECT pg_catalog.ln('591.2549953315838'::double precision)", "6.38224738853423"),
    ("SELECT pg_catalog.ln('620.6994037976392'::double precision)", "6.430846912886906"),
    ("SELECT pg_catalog.ln('208.56437439169383'::double precision)", "5.340247743665425"),
    ("SELECT pg_catalog.ln('561.2606884508718'::double precision)", "6.330185482885591"),
    ("SELECT pg_catalog.ln('61.26520293030262'::double precision)", "4.115212029732538"),
    ("SELECT pg_catalog.ln('103.51766309934112'::double precision)", "4.639742256109658"),
    ("SELECT pg_catalog.ln('582.8835205319726'::double precision)", "6.3679873731335395"),
    ("SELECT pg_catalog.ln('372.0156322807984'::double precision)", "5.918935875650447"),
    ("SELECT pg_catalog.ln('416.00578800368635'::double precision)", "6.030699173634872"),
    ("SELECT pg_catalog.ln('164.43352865256327'::double precision)", "5.102506407403211"),
    ("SELECT pg_catalog.ln('519.966642613995'::double precision)", "6.253764660698609"),
    ("SELECT pg_catalog.ln('675.3895523562953'::double precision)", "6.515289639007861"),
    ("SELECT pg_catalog.ln('521.3708716115227'::double precision)", "6.256461634214885"),
    ("SELECT pg_catalog.ln('646.0691845301169'::double precision)", "6.470906594843996"),
    ("SELECT pg_catalog.ln('54.91285641913487'::double precision)", "4.005747499954812"),
    ("SELECT pg_catalog.ln('248.96266815082924'::double precision)", "5.517302958119412"),
    ("SELECT pg_catalog.ln('617.3664015231986'::double precision)", "6.425462691285685"),
    ("SELECT pg_catalog.ln('266.8987175496716'::double precision)", "5.586869251414564"),
    ("SELECT pg_catalog.ln('653.1900372440737'::double precision)", "6.48186810875108"),
    ("SELECT pg_catalog.ln('551.2383486070698'::double precision)", "6.312167290223975"),
    ("SELECT pg_catalog.ln('144.35399637071612'::double precision)", "4.972268591009511"),
    ("SELECT pg_catalog.ln('249.10794936676768'::double precision)", "5.517886334110483"),
    ("SELECT pg_catalog.ln('445.92530450589925'::double precision)", "6.100151459307618"),
    ("SELECT pg_catalog.ln('286.53678779727295'::double precision)", "5.657866932090647"),
    ("SELECT pg_catalog.ln('665.1393884019294'::double precision)", "6.4999966253108985"),
    ("SELECT pg_catalog.ln('7.533787648298139e+149'::double precision)", "345.1045767792007"),
    ("SELECT pg_catalog.ln('8.482690720399177e+206'::double precision)", "476.47055685818145"),
    ("SELECT pg_catalog.ln('6.926617840101637e-290'::double precision)", "-665.8143053203661"),
    ("SELECT pg_catalog.ln('4.3952379127522126e+172'::double precision)", "397.52515765724223"),
    ("SELECT pg_catalog.ln('5.136715409877825e-81'::double precision)", "-184.87297868262993"),
    ("SELECT pg_catalog.ln('1.292103890464861e+47'::double precision)", "108.47777118342432"),
    ("SELECT pg_catalog.ln('2.7991881549480156e-295'::double precision)", "-678.2332730027658"),
    ("SELECT pg_catalog.ln('1.0871043144763648e-272'::double precision)", "-626.2196277253661"),
    ("SELECT pg_catalog.ln('3.561990613055137e-192'::double precision)", "-440.82601830529455"),
    ("SELECT pg_catalog.ln('1.2821527101847452e+273'::double precision)", "628.8542708574877"),
    ("SELECT pg_catalog.ln('8.184691374004324e-183'::double precision)", "-419.27080651408966"),
    ("SELECT pg_catalog.ln('2.7659700343614743e+153'::double precision)", "353.3129106277087"),
    ("SELECT pg_catalog.ln('6.211432334557013e+257'::double precision)", "593.5907604185066"),
    ("SELECT pg_catalog.ln('1.6838277270100163e+265'::double precision)", "610.7061192541339"),
    ("SELECT pg_catalog.ln('4.2568449495044804e-94'::double precision)", "-214.99447047773717"),
    ("SELECT pg_catalog.ln('7.514897039301321e-88'::double precision)", "-200.61060086105672"),
    ("SELECT pg_catalog.ln('662357435327912.5'::double precision)", "34.126826458673946"),
    ("SELECT pg_catalog.ln('2.300428923571798e+165'::double precision)", "380.7596359380753"),
    ("SELECT pg_catalog.ln('6.787681238675097e-236'::double precision)", "-541.4949725598607"),
    ("SELECT pg_catalog.ln('1.093538029222588e+149'::double precision)", "343.17459719416684"),
    ("SELECT pg_catalog.ln('2.1677368221899675e+178'::double precision)", "410.6338302371701"),
    ("SELECT pg_catalog.ln('6.55528401229675e+215'::double precision)", "496.93606643757835"),
    ("SELECT pg_catalog.ln('9.526820131033326e-279'::double precision)", "-640.167129952709"),
    ("SELECT pg_catalog.ln('3.020723855329434e+267'::double precision)", "615.8957163192717"),
    ("SELECT pg_catalog.ln('5.104092108435876e-246'::double precision)", "-564.8058902843319"),
    ("SELECT pg_catalog.ln('2.7817705340008672e-96'::double precision)", "-220.02508131971544"),
    ("SELECT pg_catalog.ln('3.1370602195851335e+66'::double precision)", "153.11390226318377"),
    ("SELECT pg_catalog.ln('7.117235232663024e+250'::double precision)", "577.6087925885042"),
    ("SELECT pg_catalog.ln('9.456185335012547e-97'::double precision)", "-221.10408496022438"),
    ("SELECT pg_catalog.ln('3.300438592000097e+254'::double precision)", "586.0506689867955"),
    ("SELECT pg_catalog.ln('1.2201753832138436e+27'::double precision)", "62.36879211598505"),
    ("SELECT pg_catalog.ln('2.95271551290945e-113'::double precision)", "-259.1093902485369"),
    ("SELECT pg_catalog.ln('1.202240621870459e-110'::double precision)", "-253.10017322868185"),
    ("SELECT pg_catalog.ln('3.0666577014714294e-194'::double precision)", "-445.58091976889546"),
    ("SELECT pg_catalog.ln('8.274453740982398e-254'::double precision)", "-582.7434407145778"),
    ("SELECT pg_catalog.ln('2.0932773485448465e-211'::double precision)", "-485.106723674615"),
    ("SELECT pg_catalog.ln('3.197071943818183e+113'::double precision)", "261.3543508816919"),
    ("SELECT pg_catalog.ln('1.0866475921864755e+298'::double precision)", "686.2534550655795"),
    ("SELECT pg_catalog.ln('8.273297754132808e-204'::double precision)", "-467.61432578015365"),
    ("SELECT pg_catalog.ln('1.3530010357957074e-271'::double precision)", "-623.6982350866432"),
    ("SELECT pg_catalog.tanh('0'::double precision)", "0"),
    ("SELECT pg_catalog.tanh('-0.0'::double precision)", "-0"),
    ("SELECT pg_catalog.tanh('1'::double precision)", "0.7615941559557649"),
    ("SELECT pg_catalog.tanh('-1'::double precision)", "-0.7615941559557649"),
    ("SELECT pg_catalog.tanh('0.5'::double precision)", "0.46211715726000974"),
    ("SELECT pg_catalog.tanh('709.78'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('709.79'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-745.1'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-745.2'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-708.5'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('1e-300'::double precision)", "1e-300"),
    ("SELECT pg_catalog.tanh('NaN'::double precision)", "NaN"),
    ("SELECT pg_catalog.tanh('Infinity'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-Infinity'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('2'::double precision)", "0.9640275800758169"),
    ("SELECT pg_catalog.tanh('10'::double precision)", "0.9999999958776927"),
    ("SELECT pg_catalog.tanh('100'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-20'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('172.06237284558267'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('338.5017849650212'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('413.27099179197535'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('619.4303972878704'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('335.85800463590294'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('591.2549953315838'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-659.3926804029394'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-48.12828387065247'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('620.6994037976392'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('208.56437439169383'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('561.2606884508718'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-541.5116494855979'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-43.30333310497076'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-354.79803433223753'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('61.26520293030262'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('103.51766309934112'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-681.6401345755369'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-396.5782793506126'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-308.7246875844456'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('582.8835205319726'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('372.0156322807984'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-476.5541026987465'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('416.00578800368635'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-505.7256142415356'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('164.43352865256327'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-522.6210744296225'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-697.5151929164515'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('519.966642613995'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-406.76106450683494'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-398.32636308537485'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('675.3895523562953'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('521.3708716115227'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-294.9727651543029'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('646.0691845301169'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('54.91285641913487'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('248.96266815082924'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-413.30867965269005'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('617.3664015231986'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('266.8987175496716'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('653.1900372440737'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('551.2383486070698'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-281.69554300458515'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-194.33409138866222'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-467.66152001835616'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-496.0173266430445'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-608.8044012740532'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-278.09725892275253'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('144.35399637071612'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-695.2636328759005'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('249.10794936676768'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-226.94439372098878'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-266.0588957556197'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('445.92530450589925'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-26.956738717945427'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-257.8896518149783'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('-26.294259268390647'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('286.53678779727295'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-620.198698649894'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('665.1393884019294'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('-667.988211446191'::double precision)", "-1"),
    ("SELECT pg_catalog.tanh('7.533787648298139e+149'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('8.482690720399177e+206'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('6.926617840101637e-290'::double precision)",
        "6.926617840101637e-290",
    ),
    ("SELECT pg_catalog.tanh('4.3952379127522126e+172'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('5.136715409877825e-81'::double precision)", "5.136715409877825e-81"),
    ("SELECT pg_catalog.tanh('1.292103890464861e+47'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('2.7991881549480156e-295'::double precision)",
        "2.7991881549480156e-295",
    ),
    (
        "SELECT pg_catalog.tanh('1.0871043144763648e-272'::double precision)",
        "1.0871043144763648e-272",
    ),
    (
        "SELECT pg_catalog.tanh('3.561990613055137e-192'::double precision)",
        "3.561990613055137e-192",
    ),
    ("SELECT pg_catalog.tanh('1.2821527101847452e+273'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('8.184691374004324e-183'::double precision)",
        "8.184691374004324e-183",
    ),
    ("SELECT pg_catalog.tanh('2.7659700343614743e+153'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('6.211432334557013e+257'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('1.6838277270100163e+265'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('4.2568449495044804e-94'::double precision)",
        "4.2568449495044804e-94",
    ),
    ("SELECT pg_catalog.tanh('7.514897039301321e-88'::double precision)", "7.514897039301321e-88"),
    ("SELECT pg_catalog.tanh('662357435327912.5'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('2.300428923571798e+165'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('6.787681238675097e-236'::double precision)",
        "6.787681238675097e-236",
    ),
    ("SELECT pg_catalog.tanh('1.093538029222588e+149'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('2.1677368221899675e+178'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('6.55528401229675e+215'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('9.526820131033326e-279'::double precision)",
        "9.526820131033326e-279",
    ),
    ("SELECT pg_catalog.tanh('3.020723855329434e+267'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('5.104092108435876e-246'::double precision)",
        "5.104092108435876e-246",
    ),
    (
        "SELECT pg_catalog.tanh('2.7817705340008672e-96'::double precision)",
        "2.7817705340008672e-96",
    ),
    ("SELECT pg_catalog.tanh('3.1370602195851335e+66'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('7.117235232663024e+250'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('9.456185335012547e-97'::double precision)", "9.456185335012547e-97"),
    ("SELECT pg_catalog.tanh('3.300438592000097e+254'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('1.2201753832138436e+27'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('2.95271551290945e-113'::double precision)", "2.95271551290945e-113"),
    (
        "SELECT pg_catalog.tanh('1.202240621870459e-110'::double precision)",
        "1.202240621870459e-110",
    ),
    (
        "SELECT pg_catalog.tanh('3.0666577014714294e-194'::double precision)",
        "3.0666577014714294e-194",
    ),
    (
        "SELECT pg_catalog.tanh('8.274453740982398e-254'::double precision)",
        "8.274453740982398e-254",
    ),
    (
        "SELECT pg_catalog.tanh('2.0932773485448465e-211'::double precision)",
        "2.0932773485448465e-211",
    ),
    ("SELECT pg_catalog.tanh('3.197071943818183e+113'::double precision)", "1"),
    ("SELECT pg_catalog.tanh('1.0866475921864755e+298'::double precision)", "1"),
    (
        "SELECT pg_catalog.tanh('8.273297754132808e-204'::double precision)",
        "8.273297754132808e-204",
    ),
    (
        "SELECT pg_catalog.tanh('1.3530010357957074e-271'::double precision)",
        "1.3530010357957074e-271",
    ),
]
RAISED = [
    ("SELECT pg_catalog.\"exp\"('1.7976931348623157e+308'::double precision) AS v", "22003"),
    ('SELECT pg_catalog."ln"((-2.25)::double precision) AS v', "2201E"),
    ("SELECT pg_catalog.\"ln\"('-Infinity'::double precision) AS v", "2201E"),
    ("SELECT pg_catalog.\"ln\"('-0'::double precision) AS v", "2201E"),
    ("SELECT pg_catalog.exp('709.79'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('-745.2'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('7.533787648298139e+149'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('8.482690720399177e+206'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('4.3952379127522126e+172'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.292103890464861e+47'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.2821527101847452e+273'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('2.7659700343614743e+153'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('6.211432334557013e+257'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.6838277270100163e+265'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('662357435327912.5'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('2.300428923571798e+165'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.093538029222588e+149'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('2.1677368221899675e+178'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('6.55528401229675e+215'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('3.020723855329434e+267'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('3.1370602195851335e+66'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('7.117235232663024e+250'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('3.300438592000097e+254'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.2201753832138436e+27'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('3.197071943818183e+113'::double precision)", "22003"),
    ("SELECT pg_catalog.exp('1.0866475921864755e+298'::double precision)", "22003"),
    ("SELECT pg_catalog.ln('0'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-0.0'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-1'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-745.1'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-745.2'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-708.5'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-Infinity'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-20'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-659.3926804029394'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-48.12828387065247'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-541.5116494855979'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-43.30333310497076'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-354.79803433223753'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-681.6401345755369'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-396.5782793506126'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-308.7246875844456'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-476.5541026987465'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-505.7256142415356'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-522.6210744296225'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-697.5151929164515'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-406.76106450683494'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-398.32636308537485'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-294.9727651543029'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-413.30867965269005'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-281.69554300458515'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-194.33409138866222'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-467.66152001835616'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-496.0173266430445'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-608.8044012740532'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-278.09725892275253'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-695.2636328759005'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-226.94439372098878'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-266.0588957556197'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-26.956738717945427'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-257.8896518149783'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-26.294259268390647'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-620.198698649894'::double precision)", "2201E"),
    ("SELECT pg_catalog.ln('-667.988211446191'::double precision)", "2201E"),
]

#: scripts/conformance/function_support.py's FLOAT_TOLERANCE.
_TOLERANCE = 1e-14
_WORDS = {"Infinity": "inf", "-Infinity": "-inf"}


def _same(want: str | None, got: object) -> bool:
    if want is None or got is None:
        return want is got
    assert isinstance(got, float)
    expected = float(_WORDS.get(want, want))
    if math.isnan(expected) or math.isnan(got):
        return math.isnan(expected) and math.isnan(got)
    if expected == 0 or got == 0:
        return expected == got and math.copysign(1, expected) == math.copysign(1, got)
    return expected == got or abs(expected - got) <= _TOLERANCE * max(abs(expected), abs(got))


@pytest.fixture(scope="module")
def runtime() -> ClickHouseFederationRuntime:
    return ClickHouseFederationRuntime.embedded()


def _answer(runtime: ClickHouseFederationRuntime, sql: str) -> object:
    ((value,),) = list(runtime.run_sync(ch(sql)).iter_rows())
    return value


@pytest.mark.parametrize(("sql", "want"), ANSWERED)
def test_clickhouse_answers_postgresql_s(runtime, sql, want):
    got = _answer(runtime, sql)
    assert _same(want, got), (want, got)


@pytest.mark.parametrize(("sql", "state"), RAISED)
def test_clickhouse_raises_postgresql_s_error(runtime, sql, state):
    with pytest.raises(Exception) as raised:
        _answer(runtime, sql)
    if isinstance(raised.value, RowRefused):
        assert raised.value.sqlstate == state
        return
    error = from_engine(raised.value)
    assert error is not None and error.sqlstate == state, str(raised.value)[:300]


@pytest.mark.parametrize("name", ["exp", "ln"])
def test_a_numeric_stays_refused_by_name(name):
    with pytest.raises(FunctionRefused):
        transpile(f"SELECT {name}(2.5::numeric)", "clickhouse", generated=False)


def test_exp_past_a_double_raises_overflow(runtime):
    with pytest.raises(Exception) as raised:
        _answer(runtime, 'SELECT pg_catalog."exp"(710.0::double precision) AS v')
    error = from_engine(raised.value)
    assert error is not None and error.sqlstate == "22003"
