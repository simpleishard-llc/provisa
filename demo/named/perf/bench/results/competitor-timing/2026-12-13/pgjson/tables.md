
PostgreSQL writes each row, against the encoder

| Read | 1 rows, 1 client | 1 rows, 16 clients | 1,000 rows, 1 client | 1,000 rows, 16 clients | 100,000 rows, 1 client | 100,000 rows, 16 clients |
|---|---|---|---|---|---|---|
| text | PostgreSQL faster (0.93x), less CPU in all (0.92x) | encoder faster (1.08x), less CPU in all (0.88x) | encoder faster (1.53x), moved, and more in all (1.50x) | encoder faster (2.32x), moved, and more in all (1.78x) | encoder faster (1.23x), moved, and more in all (1.17x) | encoder faster (2.18x), moved, and more in all (1.39x) |
| integer | same latency (1.01x), CPU only moved to PostgreSQL (0.96x) | same latency (1.04x), less CPU in all (0.86x) | encoder faster (1.21x), moved, and more in all (1.31x) | encoder faster (2.47x), moved, and more in all (1.58x) | encoder faster (1.28x), moved, and more in all (1.18x) | encoder faster (1.82x), moved, and more in all (1.37x) |
| decimal | encoder faster (1.08x), CPU only moved to PostgreSQL (1.02x) | encoder faster (1.16x), less CPU in all (0.93x) | encoder faster (1.20x), moved, and more in all (1.22x) | encoder faster (2.69x), moved, and more in all (1.59x) | encoder faster (1.23x), moved, and more in all (1.15x) | encoder faster (1.87x), moved, and more in all (1.33x) |
| date | PostgreSQL faster (0.87x), less CPU in all (0.80x) | same latency (0.98x), less CPU in all (0.81x) | PostgreSQL faster (0.88x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.40x), moved, and more in all (1.05x) | PostgreSQL faster (0.94x), less CPU in all (0.90x) | encoder faster (1.61x), CPU only moved to PostgreSQL (1.04x) |
| timestamptz | same latency (0.97x), less CPU in all (0.87x) | encoder faster (1.09x), less CPU in all (0.88x) | PostgreSQL faster (0.74x), less CPU in all (0.86x) | encoder faster (1.21x), less CPU in all (0.92x) | PostgreSQL faster (0.76x), less CPU in all (0.76x) | encoder faster (1.31x), less CPU in all (0.83x) |
| float | PostgreSQL faster (0.90x), less CPU in all (0.91x) | same latency (1.04x), less CPU in all (0.85x) | PostgreSQL faster (0.76x), less CPU in all (0.78x) | encoder faster (1.31x), CPU only moved to PostgreSQL (1.04x) | PostgreSQL faster (0.85x), less CPU in all (0.81x) | encoder faster (1.45x), CPU only moved to PostgreSQL (0.95x) |
| trips | same latency (1.02x), less CPU in all (0.93x) | encoder faster (1.14x), less CPU in all (0.94x) | encoder faster (1.56x), moved, and more in all (1.67x) | encoder faster (3.35x), moved, and more in all (1.99x) | encoder faster (1.60x), moved, and more in all (1.54x) | encoder faster (2.87x), moved, and more in all (1.58x) |
| text_integer | PostgreSQL faster (0.86x), less CPU in all (0.88x) | same latency (1.04x), less CPU in all (0.85x) | encoder faster (1.37x), moved, and more in all (1.47x) | encoder faster (2.75x), moved, and more in all (1.87x) | encoder faster (1.39x), moved, and more in all (1.30x) | encoder faster (2.44x), moved, and more in all (1.44x) |
| money_time | same latency (0.95x), CPU only moved to PostgreSQL (0.95x) | encoder faster (1.14x), less CPU in all (0.90x) | encoder faster (1.12x), moved, and more in all (1.14x) | encoder faster (1.96x), moved, and more in all (1.39x) | encoder faster (1.08x), CPU only moved to PostgreSQL (1.04x) | encoder faster (1.76x), moved, and more in all (1.17x) |

PostgreSQL writes the whole list, against the encoder

| Read | 1 rows, 1 client | 1 rows, 16 clients | 1,000 rows, 1 client | 1,000 rows, 16 clients | 100,000 rows, 1 client | 100,000 rows, 16 clients |
|---|---|---|---|---|---|---|
| text | same latency (1.00x), moved, and more in all (1.06x) | encoder faster (1.22x), CPU only moved to PostgreSQL (0.97x) | encoder faster (1.66x), moved, and more in all (1.41x) | encoder faster (2.24x), moved, and more in all (1.62x) | encoder faster (1.36x), moved, and more in all (1.25x) | encoder faster (1.86x), moved, and more in all (1.36x) |
| integer | same latency (0.99x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.20x), CPU only moved to PostgreSQL (0.98x) | encoder faster (1.22x), moved, and more in all (1.09x) | encoder faster (2.37x), moved, and more in all (1.48x) | encoder faster (1.22x), moved, and more in all (1.07x) | encoder faster (1.69x), moved, and more in all (1.25x) |
| decimal | encoder faster (1.11x), moved, and more in all (1.06x) | encoder faster (1.34x), moved, and more in all (1.06x) | encoder faster (1.22x), moved, and more in all (1.15x) | encoder faster (2.69x), moved, and more in all (1.53x) | encoder faster (1.21x), moved, and more in all (1.10x) | encoder faster (1.89x), moved, and more in all (1.22x) |
| date | PostgreSQL faster (0.90x), less CPU in all (0.89x) | encoder faster (1.12x), less CPU in all (0.90x) | PostgreSQL faster (0.88x), less CPU in all (0.79x) | encoder faster (1.44x), CPU only moved to PostgreSQL (0.99x) | PostgreSQL faster (0.90x), less CPU in all (0.82x) | encoder faster (1.42x), less CPU in all (0.93x) |
| timestamptz | PostgreSQL faster (0.84x), less CPU in all (0.82x) | encoder faster (1.19x), less CPU in all (0.93x) | PostgreSQL faster (0.73x), less CPU in all (0.68x) | encoder faster (1.22x), less CPU in all (0.85x) | PostgreSQL faster (0.83x), less CPU in all (0.78x) | encoder faster (1.17x), less CPU in all (0.82x) |
| float | same latency (0.96x), less CPU in all (0.95x) | encoder faster (1.18x), less CPU in all (0.93x) | PostgreSQL faster (0.81x), less CPU in all (0.75x) | encoder faster (1.24x), less CPU in all (0.94x) | PostgreSQL faster (0.89x), less CPU in all (0.83x) | encoder faster (1.37x), less CPU in all (0.92x) |
| trips | encoder faster (1.17x), CPU only moved to PostgreSQL (1.04x) | encoder faster (1.26x), CPU only moved to PostgreSQL (1.01x) | encoder faster (1.41x), moved, and more in all (1.34x) | encoder faster (3.01x), moved, and more in all (1.76x) | encoder faster (1.65x), moved, and more in all (1.53x) | encoder faster (2.80x), moved, and more in all (1.58x) |
| text_integer | same latency (0.99x), CPU only moved to PostgreSQL (0.95x) | encoder faster (1.23x), CPU only moved to PostgreSQL (0.99x) | encoder faster (1.39x), moved, and more in all (1.34x) | encoder faster (2.70x), moved, and more in all (1.74x) | encoder faster (1.43x), moved, and more in all (1.27x) | encoder faster (2.52x), moved, and more in all (1.40x) |
| money_time | encoder faster (1.07x), moved, and more in all (1.05x) | encoder faster (1.30x), CPU only moved to PostgreSQL (1.00x) | encoder faster (1.14x), moved, and more in all (1.06x) | encoder faster (2.07x), moved, and more in all (1.27x) | encoder faster (1.16x), moved, and more in all (1.06x) | encoder faster (1.78x), moved, and more in all (1.13x) |

1 rows, 1 client

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 0.075 | 0.108 | 12,251.5 | 295 | 0.026 | 0.031 | 0.057 |
| text | PostgreSQL writes each row | 0.070 | 0.110 | 12,813.2 | 332 | 0.016 | 0.036 | 0.052 |
| text | PostgreSQL writes the whole list | 0.075 | 0.185 | 11,481.3 | 334 | 0.017 | 0.043 | 0.060 |
| text | typed columns read, nothing written | 0.069 | 0.107 | 13,396.2 | 295 | 0.016 | 0.033 | 0.049 |
| integer | typed columns, encoder writes | 0.073 | 0.107 | 12,745.1 | 78 | 0.025 | 0.030 | 0.056 |
| integer | PostgreSQL writes each row | 0.074 | 0.103 | 12,703.8 | 99 | 0.017 | 0.036 | 0.053 |
| integer | PostgreSQL writes the whole list | 0.073 | 0.103 | 12,974.1 | 101 | 0.014 | 0.040 | 0.054 |
| integer | typed columns read, nothing written | 0.069 | 0.096 | 13,640.9 | 78 | 0.016 | 0.032 | 0.048 |
| decimal | typed columns, encoder writes | 0.070 | 0.103 | 12,937.6 | 86 | 0.023 | 0.032 | 0.055 |
| decimal | typed columns, encoder writes, decimals as numbers | 0.078 | 0.124 | 11,253.6 | 86 | 0.028 | 0.031 | 0.059 |
| decimal | PostgreSQL writes each row | 0.076 | 0.110 | 12,459.3 | 123 | 0.016 | 0.040 | 0.056 |
| decimal | PostgreSQL writes each row, nothing formatted | 0.067 | 0.093 | 13,875.0 | 107 | 0.014 | 0.033 | 0.047 |
| decimal | PostgreSQL writes the whole list | 0.078 | 0.107 | 12,405.7 | 125 | 0.015 | 0.043 | 0.058 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 0.075 | 0.113 | 12,076.3 | 109 | 0.017 | 0.041 | 0.058 |
| decimal | typed columns read, nothing written | 0.066 | 0.104 | 13,455.8 | 86 | 0.015 | 0.034 | 0.049 |
| date | typed columns, encoder writes | 0.079 | 0.127 | 11,186.6 | 119 | 0.027 | 0.034 | 0.061 |
| date | PostgreSQL writes each row | 0.069 | 0.092 | 14,233.3 | 156 | 0.013 | 0.036 | 0.049 |
| date | PostgreSQL writes the whole list | 0.071 | 0.119 | 12,768.1 | 158 | 0.016 | 0.039 | 0.054 |
| date | typed columns read, nothing written | 0.065 | 0.082 | 14,990.7 | 119 | 0.017 | 0.029 | 0.046 |
| timestamptz | typed columns, encoder writes | 0.082 | 0.127 | 10,927.8 | 270 | 0.029 | 0.033 | 0.063 |
| timestamptz | PostgreSQL writes each row | 0.079 | 0.111 | 11,951.0 | 331 | 0.017 | 0.038 | 0.055 |
| timestamptz | PostgreSQL writes the whole list | 0.069 | 0.093 | 13,639.1 | 333 | 0.014 | 0.037 | 0.051 |
| timestamptz | typed columns read, nothing written | 0.066 | 0.098 | 13,838.8 | 270 | 0.014 | 0.034 | 0.049 |
| float | typed columns, encoder writes | 0.073 | 0.103 | 12,615.1 | 146 | 0.025 | 0.030 | 0.056 |
| float | PostgreSQL writes each row | 0.066 | 0.117 | 13,368.3 | 167 | 0.015 | 0.036 | 0.051 |
| float | PostgreSQL writes the whole list | 0.070 | 0.107 | 12,791.2 | 169 | 0.015 | 0.038 | 0.053 |
| float | typed columns read, nothing written | 0.065 | 0.109 | 13,444.3 | 146 | 0.016 | 0.033 | 0.049 |
| trips | typed columns, encoder writes | 0.075 | 0.116 | 12,406.2 | 61 | 0.026 | 0.033 | 0.058 |
| trips | typed columns, encoder writes, decimals as numbers | 0.089 | 0.130 | 10,548.6 | 61 | 0.029 | 0.036 | 0.065 |
| trips | PostgreSQL writes each row | 0.076 | 0.101 | 12,689.4 | 168 | 0.016 | 0.039 | 0.054 |
| trips | PostgreSQL writes each row, nothing formatted | 0.072 | 0.121 | 11,998.2 | 162 | 0.017 | 0.038 | 0.055 |
| trips | PostgreSQL writes the whole list | 0.087 | 0.131 | 11,076.5 | 170 | 0.016 | 0.045 | 0.061 |
| trips | PostgreSQL writes the whole list, nothing formatted | 0.075 | 0.186 | 10,870.3 | 164 | 0.019 | 0.043 | 0.062 |
| trips | typed columns read, nothing written | 0.064 | 0.093 | 14,513.1 | 61 | 0.016 | 0.030 | 0.045 |
| text_integer | typed columns, encoder writes | 0.076 | 0.105 | 12,225.5 | 111 | 0.024 | 0.032 | 0.057 |
| text_integer | PostgreSQL writes each row | 0.066 | 0.092 | 14,151.2 | 182 | 0.014 | 0.036 | 0.050 |
| text_integer | PostgreSQL writes the whole list | 0.075 | 0.104 | 12,740.1 | 184 | 0.015 | 0.039 | 0.054 |
| text_integer | typed columns read, nothing written | 0.064 | 0.093 | 14,537.6 | 111 | 0.016 | 0.029 | 0.045 |
| money_time | typed columns, encoder writes | 0.072 | 0.096 | 12,957.3 | 151 | 0.024 | 0.030 | 0.055 |
| money_time | typed columns, encoder writes, decimals as numbers | 0.080 | 0.123 | 11,369.0 | 151 | 0.029 | 0.035 | 0.063 |
| money_time | PostgreSQL writes each row | 0.069 | 0.101 | 13,066.6 | 232 | 0.015 | 0.037 | 0.052 |
| money_time | PostgreSQL writes each row, nothing formatted | 0.068 | 0.114 | 13,274.4 | 226 | 0.015 | 0.036 | 0.052 |
| money_time | PostgreSQL writes the whole list | 0.078 | 0.106 | 12,158.4 | 234 | 0.017 | 0.041 | 0.058 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 0.081 | 0.123 | 11,414.7 | 228 | 0.016 | 0.044 | 0.060 |
| money_time | typed columns read, nothing written | 0.070 | 0.092 | 13,751.9 | 151 | 0.015 | 0.034 | 0.049 |

1,000 rows, 1 client

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 2.011 | 2.544 | 477.4 | 295,000 | 1.394 | 1.061 | 2.455 |
| text | PostgreSQL writes each row | 3.072 | 4.359 | 303.8 | 332,000 | 0.467 | 3.210 | 3.677 |
| text | PostgreSQL writes the whole list | 3.329 | 3.774 | 296.7 | 323,011 | 0.340 | 3.128 | 3.468 |
| text | typed columns read, nothing written | 0.790 | 1.106 | 1,160.5 | 295,000 | 0.351 | 0.827 | 1.178 |
| integer | typed columns, encoder writes | 1.414 | 1.659 | 699.7 | 86,107 | 0.826 | 0.744 | 1.570 |
| integer | PostgreSQL writes each row | 1.718 | 2.810 | 530.4 | 107,107 | 0.218 | 1.837 | 2.054 |
| integer | PostgreSQL writes the whole list | 1.723 | 1.930 | 571.4 | 98,118 | 0.081 | 1.624 | 1.705 |
| integer | typed columns read, nothing written | 0.606 | 0.898 | 1,577.2 | 86,107 | 0.207 | 0.590 | 0.798 |
| decimal | typed columns, encoder writes | 2.482 | 2.889 | 410.9 | 101,971 | 1.217 | 1.455 | 2.673 |
| decimal | typed columns, encoder writes, decimals as numbers | 2.547 | 3.008 | 383.0 | 101,971 | 1.506 | 1.280 | 2.787 |
| decimal | PostgreSQL writes each row | 2.973 | 3.741 | 328.1 | 138,971 | 0.275 | 2.993 | 3.268 |
| decimal | PostgreSQL writes each row, nothing formatted | 2.584 | 2.770 | 382.6 | 122,971 | 0.253 | 2.566 | 2.819 |
| decimal | PostgreSQL writes the whole list | 3.039 | 3.323 | 325.3 | 129,982 | 0.126 | 2.959 | 3.086 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 2.748 | 3.145 | 356.8 | 113,982 | 0.116 | 2.630 | 2.746 |
| decimal | typed columns read, nothing written | 1.092 | 1.582 | 823.7 | 101,971 | 0.273 | 1.175 | 1.448 |
| date | typed columns, encoder writes | 1.951 | 2.321 | 498.6 | 119,000 | 1.166 | 1.026 | 2.193 |
| date | PostgreSQL writes each row | 1.710 | 2.971 | 509.9 | 156,000 | 0.261 | 1.894 | 2.155 |
| date | PostgreSQL writes the whole list | 1.713 | 1.968 | 573.2 | 147,011 | 0.127 | 1.613 | 1.740 |
| date | typed columns read, nothing written | 0.814 | 0.885 | 1,209.3 | 119,000 | 0.230 | 0.794 | 1.025 |
| timestamptz | typed columns, encoder writes | 3.838 | 4.751 | 251.9 | 269,176 | 2.405 | 1.931 | 4.336 |
| timestamptz | PostgreSQL writes each row | 2.854 | 4.815 | 303.6 | 330,176 | 0.504 | 3.246 | 3.750 |
| timestamptz | PostgreSQL writes the whole list | 2.799 | 3.259 | 351.8 | 321,187 | 0.335 | 2.614 | 2.949 |
| timestamptz | typed columns read, nothing written | 1.547 | 1.758 | 633.6 | 269,176 | 0.399 | 1.531 | 1.930 |
| float | typed columns, encoder writes | 2.809 | 3.315 | 352.2 | 174,403 | 1.807 | 1.306 | 3.113 |
| float | PostgreSQL writes each row | 2.143 | 2.453 | 457.0 | 195,403 | 0.323 | 2.108 | 2.431 |
| float | PostgreSQL writes the whole list | 2.282 | 2.778 | 426.6 | 186,414 | 0.159 | 2.187 | 2.346 |
| float | typed columns read, nothing written | 0.965 | 1.695 | 940.7 | 174,403 | 0.306 | 1.012 | 1.318 |
| trips | typed columns, encoder writes | 1.735 | 1.957 | 589.3 | 63,215 | 0.896 | 0.954 | 1.850 |
| trips | typed columns, encoder writes, decimals as numbers | 1.643 | 2.042 | 590.5 | 63,215 | 0.974 | 0.839 | 1.813 |
| trips | PostgreSQL writes each row | 2.699 | 3.407 | 361.8 | 170,215 | 0.361 | 2.729 | 3.090 |
| trips | PostgreSQL writes each row, nothing formatted | 2.138 | 2.951 | 446.6 | 164,215 | 0.296 | 2.175 | 2.471 |
| trips | PostgreSQL writes the whole list | 2.443 | 2.766 | 402.5 | 161,226 | 0.131 | 2.347 | 2.478 |
| trips | PostgreSQL writes the whole list, nothing formatted | 2.114 | 2.298 | 468.5 | 155,226 | 0.120 | 2.011 | 2.130 |
| trips | typed columns read, nothing written | 0.661 | 0.744 | 1,482.3 | 63,215 | 0.202 | 0.619 | 0.821 |
| text_integer | typed columns, encoder writes | 1.695 | 1.935 | 610.5 | 113,880 | 0.897 | 0.888 | 1.785 |
| text_integer | PostgreSQL writes each row | 2.328 | 2.522 | 424.0 | 184,880 | 0.315 | 2.307 | 2.622 |
| text_integer | PostgreSQL writes the whole list | 2.360 | 2.616 | 418.9 | 175,891 | 0.147 | 2.253 | 2.400 |
| text_integer | typed columns read, nothing written | 0.641 | 0.974 | 1,471.0 | 113,880 | 0.224 | 0.632 | 0.855 |
| money_time | typed columns, encoder writes | 2.529 | 2.953 | 387.3 | 157,815 | 1.476 | 1.334 | 2.811 |
| money_time | typed columns, encoder writes, decimals as numbers | 2.663 | 3.042 | 369.9 | 157,815 | 1.638 | 1.301 | 2.939 |
| money_time | PostgreSQL writes each row | 2.824 | 3.246 | 346.7 | 238,815 | 0.393 | 2.823 | 3.216 |
| money_time | PostgreSQL writes each row, nothing formatted | 3.371 | 3.562 | 338.5 | 232,815 | 0.351 | 2.963 | 3.314 |
| money_time | PostgreSQL writes the whole list | 2.890 | 3.231 | 340.4 | 229,826 | 0.186 | 2.787 | 2.973 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 2.716 | 3.066 | 362.6 | 223,826 | 0.216 | 2.595 | 2.811 |
| money_time | typed columns read, nothing written | 1.120 | 1.298 | 870.6 | 157,815 | 0.287 | 1.106 | 1.393 |

100,000 rows, 1 client

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 258.974 | 264.771 | 3.9 | 29,500,000 | 160.724 | 137.936 | 298.660 |
| text | PostgreSQL writes each row | 318.783 | 323.386 | 3.1 | 33,200,000 | 35.157 | 312.962 | 348.119 |
| text | PostgreSQL writes the whole list | 352.884 | 361.311 | 2.8 | 32,300,011 | 20.237 | 352.428 | 372.665 |
| text | typed columns read, nothing written | 136.894 | 141.541 | 7.3 | 29,500,000 | 36.223 | 135.996 | 172.219 |
| integer | typed columns, encoder writes | 140.645 | 159.817 | 7.0 | 8,611,118 | 92.637 | 73.854 | 166.491 |
| integer | PostgreSQL writes each row | 180.405 | 186.514 | 5.5 | 10,711,118 | 15.671 | 181.030 | 196.701 |
| integer | PostgreSQL writes the whole list | 171.413 | 174.565 | 5.8 | 9,811,129 | 8.100 | 170.853 | 178.953 |
| integer | typed columns read, nothing written | 91.256 | 93.913 | 11.9 | 8,611,118 | 20.995 | 86.174 | 107.169 |
| decimal | typed columns, encoder writes | 249.483 | 286.176 | 3.9 | 10,210,924 | 124.829 | 158.636 | 283.465 |
| decimal | typed columns, encoder writes, decimals as numbers | 280.708 | 291.834 | 3.5 | 10,210,924 | 162.969 | 152.426 | 315.394 |
| decimal | PostgreSQL writes each row | 307.958 | 313.866 | 3.2 | 13,910,924 | 18.251 | 306.401 | 324.652 |
| decimal | PostgreSQL writes each row, nothing formatted | 267.189 | 271.900 | 3.7 | 12,310,924 | 16.953 | 267.748 | 284.700 |
| decimal | PostgreSQL writes the whole list | 301.366 | 314.448 | 3.3 | 13,010,935 | 10.025 | 302.233 | 312.258 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 258.455 | 267.290 | 3.9 | 11,410,935 | 8.685 | 258.724 | 267.409 |
| decimal | typed columns read, nothing written | 175.094 | 183.195 | 6.1 | 10,210,924 | 28.462 | 166.897 | 195.358 |
| date | typed columns, encoder writes | 193.803 | 221.287 | 5.1 | 11,900,000 | 122.640 | 99.859 | 222.499 |
| date | PostgreSQL writes each row | 182.364 | 185.382 | 5.5 | 15,600,000 | 19.886 | 180.651 | 200.537 |
| date | PostgreSQL writes the whole list | 173.834 | 177.564 | 5.8 | 14,700,011 | 10.929 | 171.801 | 182.730 |
| date | typed columns read, nothing written | 96.614 | 101.981 | 10.2 | 11,900,000 | 26.443 | 97.772 | 124.215 |
| timestamptz | typed columns, encoder writes | 367.156 | 390.143 | 2.7 | 26,917,320 | 234.415 | 178.696 | 413.111 |
| timestamptz | PostgreSQL writes each row | 280.094 | 300.094 | 3.5 | 33,017,320 | 36.886 | 278.157 | 315.044 |
| timestamptz | PostgreSQL writes the whole list | 304.908 | 320.344 | 3.3 | 32,117,331 | 21.408 | 300.455 | 321.863 |
| timestamptz | typed columns read, nothing written | 176.103 | 216.884 | 5.5 | 26,917,320 | 38.115 | 183.899 | 222.014 |
| float | typed columns, encoder writes | 267.880 | 276.554 | 3.7 | 17,672,147 | 187.819 | 116.623 | 304.442 |
| float | PostgreSQL writes each row | 226.754 | 231.430 | 4.4 | 19,772,147 | 22.689 | 223.401 | 246.090 |
| float | PostgreSQL writes the whole list | 238.434 | 252.868 | 4.2 | 18,872,158 | 12.643 | 238.990 | 251.634 |
| float | typed columns read, nothing written | 111.769 | 140.891 | 8.6 | 17,672,147 | 28.713 | 115.731 | 144.444 |
| trips | typed columns, encoder writes | 155.416 | 158.224 | 6.4 | 6,533,169 | 94.624 | 79.021 | 173.646 |
| trips | typed columns, encoder writes, decimals as numbers | 169.852 | 174.649 | 5.9 | 6,533,169 | 112.214 | 78.685 | 190.899 |
| trips | PostgreSQL writes each row | 247.943 | 252.393 | 4.0 | 17,233,169 | 20.224 | 247.250 | 267.475 |
| trips | PostgreSQL writes each row, nothing formatted | 220.970 | 228.860 | 4.5 | 16,633,169 | 19.776 | 218.668 | 238.443 |
| trips | PostgreSQL writes the whole list | 255.909 | 260.414 | 3.9 | 16,333,180 | 12.371 | 252.564 | 264.935 |
| trips | PostgreSQL writes the whole list, nothing formatted | 229.694 | 242.060 | 4.3 | 15,733,180 | 12.240 | 228.910 | 241.151 |
| trips | typed columns read, nothing written | 80.174 | 101.883 | 12.2 | 6,533,169 | 19.026 | 82.142 | 101.168 |
| text_integer | typed columns, encoder writes | 175.671 | 178.802 | 5.7 | 11,589,494 | 111.576 | 93.072 | 204.648 |
| text_integer | PostgreSQL writes each row | 244.726 | 257.140 | 4.1 | 18,689,494 | 22.369 | 243.937 | 266.306 |
| text_integer | PostgreSQL writes the whole list | 250.485 | 256.327 | 4.0 | 17,789,505 | 13.164 | 246.069 | 259.233 |
| text_integer | typed columns read, nothing written | 92.888 | 97.252 | 10.7 | 11,589,494 | 24.042 | 93.288 | 117.330 |
| money_time | typed columns, encoder writes | 268.474 | 304.970 | 3.7 | 16,001,200 | 160.977 | 146.146 | 307.123 |
| money_time | typed columns, encoder writes, decimals as numbers | 279.985 | 286.339 | 3.6 | 16,001,200 | 174.650 | 139.138 | 313.787 |
| money_time | PostgreSQL writes each row | 289.893 | 309.586 | 3.4 | 24,101,200 | 26.425 | 292.779 | 319.204 |
| money_time | PostgreSQL writes each row, nothing formatted | 273.826 | 280.265 | 3.6 | 23,501,200 | 26.464 | 271.884 | 298.349 |
| money_time | PostgreSQL writes the whole list | 310.348 | 320.575 | 3.2 | 23,201,211 | 15.446 | 310.248 | 325.693 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 288.960 | 297.292 | 3.5 | 22,601,211 | 14.867 | 288.223 | 303.091 |
| money_time | typed columns read, nothing written | 135.779 | 139.478 | 7.3 | 16,001,200 | 28.899 | 135.646 | 164.544 |

1 rows, 16 clients

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 0.202 | 0.353 | 73,501.4 | 295 | 0.036 | 0.051 | 0.086 |
| text | PostgreSQL writes each row | 0.219 | 0.365 | 69,640.6 | 332 | 0.019 | 0.057 | 0.076 |
| text | PostgreSQL writes the whole list | 0.248 | 0.395 | 62,072.0 | 334 | 0.020 | 0.064 | 0.084 |
| text | typed columns read, nothing written | 0.193 | 0.337 | 77,484.3 | 295 | 0.020 | 0.050 | 0.069 |
| integer | typed columns, encoder writes | 0.201 | 0.354 | 74,000.6 | 78 | 0.035 | 0.050 | 0.085 |
| integer | PostgreSQL writes each row | 0.210 | 0.347 | 72,424.6 | 99 | 0.019 | 0.055 | 0.073 |
| integer | PostgreSQL writes the whole list | 0.242 | 0.400 | 63,230.1 | 101 | 0.020 | 0.063 | 0.083 |
| integer | typed columns read, nothing written | 0.199 | 0.355 | 74,737.5 | 78 | 0.020 | 0.051 | 0.071 |
| decimal | typed columns, encoder writes | 0.205 | 0.358 | 72,377.1 | 86 | 0.036 | 0.051 | 0.088 |
| decimal | typed columns, encoder writes, decimals as numbers | 0.211 | 0.380 | 69,656.9 | 86 | 0.039 | 0.053 | 0.091 |
| decimal | PostgreSQL writes each row | 0.237 | 0.390 | 64,356.7 | 123 | 0.020 | 0.062 | 0.081 |
| decimal | PostgreSQL writes each row, nothing formatted | 0.216 | 0.372 | 69,503.6 | 107 | 0.020 | 0.057 | 0.076 |
| decimal | PostgreSQL writes the whole list | 0.275 | 0.459 | 55,243.9 | 125 | 0.021 | 0.072 | 0.093 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 0.255 | 0.430 | 59,457.4 | 109 | 0.021 | 0.067 | 0.088 |
| decimal | typed columns read, nothing written | 0.197 | 0.346 | 75,870.4 | 86 | 0.020 | 0.051 | 0.071 |
| date | typed columns, encoder writes | 0.215 | 0.392 | 68,581.8 | 119 | 0.038 | 0.053 | 0.091 |
| date | PostgreSQL writes each row | 0.210 | 0.349 | 72,559.0 | 156 | 0.019 | 0.055 | 0.074 |
| date | PostgreSQL writes the whole list | 0.240 | 0.396 | 63,409.1 | 158 | 0.020 | 0.063 | 0.082 |
| date | typed columns read, nothing written | 0.194 | 0.340 | 77,038.1 | 119 | 0.020 | 0.050 | 0.070 |
| timestamptz | typed columns, encoder writes | 0.207 | 0.354 | 72,112.0 | 270 | 0.038 | 0.052 | 0.090 |
| timestamptz | PostgreSQL writes each row | 0.226 | 0.393 | 66,330.0 | 331 | 0.020 | 0.059 | 0.080 |
| timestamptz | PostgreSQL writes the whole list | 0.247 | 0.407 | 61,652.2 | 333 | 0.020 | 0.065 | 0.084 |
| timestamptz | typed columns read, nothing written | 0.195 | 0.333 | 77,060.9 | 270 | 0.019 | 0.051 | 0.070 |
| float | typed columns, encoder writes | 0.206 | 0.365 | 71,806.3 | 146 | 0.038 | 0.051 | 0.089 |
| float | PostgreSQL writes each row | 0.214 | 0.367 | 70,252.9 | 167 | 0.019 | 0.056 | 0.075 |
| float | PostgreSQL writes the whole list | 0.243 | 0.394 | 63,149.2 | 169 | 0.020 | 0.063 | 0.083 |
| float | typed columns read, nothing written | 0.197 | 0.348 | 75,653.0 | 146 | 0.020 | 0.051 | 0.071 |
| trips | typed columns, encoder writes | 0.203 | 0.357 | 73,245.5 | 61 | 0.037 | 0.050 | 0.087 |
| trips | typed columns, encoder writes, decimals as numbers | 0.197 | 0.336 | 75,775.8 | 61 | 0.037 | 0.049 | 0.085 |
| trips | PostgreSQL writes each row | 0.231 | 0.407 | 64,557.9 | 168 | 0.021 | 0.061 | 0.082 |
| trips | PostgreSQL writes each row, nothing formatted | 0.209 | 0.343 | 73,083.9 | 162 | 0.019 | 0.054 | 0.073 |
| trips | PostgreSQL writes the whole list | 0.256 | 0.435 | 58,965.1 | 170 | 0.021 | 0.067 | 0.088 |
| trips | PostgreSQL writes the whole list, nothing formatted | 0.252 | 0.434 | 59,724.9 | 164 | 0.021 | 0.066 | 0.087 |
| trips | typed columns read, nothing written | 0.191 | 0.332 | 78,357.3 | 61 | 0.020 | 0.049 | 0.069 |
| text_integer | typed columns, encoder writes | 0.207 | 0.363 | 71,596.1 | 111 | 0.037 | 0.052 | 0.089 |
| text_integer | PostgreSQL writes each row | 0.216 | 0.366 | 69,974.5 | 182 | 0.019 | 0.056 | 0.076 |
| text_integer | PostgreSQL writes the whole list | 0.255 | 0.438 | 59,065.2 | 184 | 0.021 | 0.067 | 0.088 |
| text_integer | typed columns read, nothing written | 0.193 | 0.332 | 77,785.6 | 111 | 0.020 | 0.050 | 0.069 |
| money_time | typed columns, encoder writes | 0.204 | 0.350 | 73,249.6 | 151 | 0.038 | 0.051 | 0.089 |
| money_time | typed columns, encoder writes, decimals as numbers | 0.213 | 0.375 | 69,462.3 | 151 | 0.040 | 0.054 | 0.094 |
| money_time | PostgreSQL writes each row | 0.233 | 0.387 | 65,346.8 | 232 | 0.020 | 0.061 | 0.080 |
| money_time | PostgreSQL writes each row, nothing formatted | 0.223 | 0.377 | 67,728.6 | 226 | 0.020 | 0.058 | 0.078 |
| money_time | PostgreSQL writes the whole list | 0.266 | 0.432 | 57,640.6 | 234 | 0.020 | 0.069 | 0.090 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 0.254 | 0.418 | 60,036.0 | 228 | 0.020 | 0.066 | 0.086 |
| money_time | typed columns read, nothing written | 0.209 | 0.382 | 70,658.6 | 151 | 0.021 | 0.054 | 0.075 |

1,000 rows, 16 clients

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 10.448 | 16.752 | 1,581.0 | 295,000 | 2.529 | 1.279 | 3.808 |
| text | PostgreSQL writes each row | 24.275 | 33.681 | 665.5 | 332,000 | 0.758 | 6.009 | 6.767 |
| text | PostgreSQL writes the whole list | 23.433 | 33.742 | 684.4 | 323,011 | 0.337 | 5.842 | 6.178 |
| text | typed columns read, nothing written | 5.864 | 12.272 | 2,547.7 | 295,000 | 0.628 | 1.570 | 2.198 |
| integer | typed columns, encoder writes | 5.977 | 11.655 | 2,521.5 | 86,107 | 1.585 | 1.021 | 2.606 |
| integer | PostgreSQL writes each row | 14.753 | 24.096 | 1,067.0 | 107,107 | 0.358 | 3.748 | 4.106 |
| integer | PostgreSQL writes the whole list | 14.177 | 23.639 | 1,074.5 | 98,118 | 0.140 | 3.721 | 3.861 |
| integer | typed columns read, nothing written | 4.161 | 11.682 | 3,150.9 | 86,107 | 0.365 | 1.269 | 1.635 |
| decimal | typed columns, encoder writes | 8.920 | 15.805 | 1,732.4 | 101,971 | 2.296 | 1.755 | 4.051 |
| decimal | typed columns, encoder writes, decimals as numbers | 11.991 | 22.418 | 1,282.2 | 101,971 | 3.106 | 1.666 | 4.772 |
| decimal | PostgreSQL writes each row | 23.953 | 33.550 | 664.8 | 138,971 | 0.443 | 6.014 | 6.457 |
| decimal | PostgreSQL writes each row, nothing formatted | 20.690 | 27.849 | 773.7 | 122,971 | 0.406 | 5.167 | 5.573 |
| decimal | PostgreSQL writes the whole list | 24.006 | 34.131 | 664.7 | 129,982 | 0.185 | 6.016 | 6.201 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 19.474 | 31.537 | 780.3 | 113,982 | 0.166 | 5.124 | 5.290 |
| decimal | typed columns read, nothing written | 7.301 | 15.631 | 2,034.2 | 101,971 | 0.407 | 1.967 | 2.373 |
| date | typed columns, encoder writes | 9.831 | 15.878 | 1,668.8 | 119,000 | 2.393 | 1.405 | 3.798 |
| date | PostgreSQL writes each row | 13.801 | 25.986 | 1,112.4 | 156,000 | 0.394 | 3.596 | 3.990 |
| date | PostgreSQL writes the whole list | 14.177 | 22.527 | 1,115.9 | 147,011 | 0.189 | 3.585 | 3.773 |
| date | typed columns read, nothing written | 5.682 | 14.717 | 2,374.0 | 119,000 | 0.424 | 1.685 | 2.109 |
| timestamptz | typed columns, encoder writes | 17.078 | 27.697 | 903.6 | 269,176 | 4.374 | 2.690 | 7.064 |
| timestamptz | PostgreSQL writes each row | 20.652 | 35.029 | 705.0 | 330,176 | 0.813 | 5.672 | 6.484 |
| timestamptz | PostgreSQL writes the whole list | 20.761 | 34.787 | 713.5 | 321,187 | 0.337 | 5.633 | 5.970 |
| timestamptz | typed columns read, nothing written | 12.873 | 25.796 | 1,226.3 | 269,176 | 0.675 | 3.261 | 3.936 |
| float | typed columns, encoder writes | 13.633 | 23.884 | 1,151.6 | 174,403 | 3.451 | 1.552 | 5.003 |
| float | PostgreSQL writes each row | 17.865 | 30.586 | 855.8 | 195,403 | 0.510 | 4.672 | 5.182 |
| float | PostgreSQL writes the whole list | 16.922 | 26.571 | 889.6 | 186,414 | 0.222 | 4.495 | 4.716 |
| float | typed columns read, nothing written | 6.703 | 13.850 | 2,218.0 | 174,403 | 0.484 | 1.803 | 2.287 |
| trips | typed columns, encoder writes | 6.159 | 13.035 | 2,333.8 | 63,215 | 1.711 | 1.205 | 2.916 |
| trips | typed columns, encoder writes, decimals as numbers | 8.020 | 13.977 | 1,971.1 | 63,215 | 2.028 | 1.141 | 3.168 |
| trips | PostgreSQL writes each row | 20.603 | 31.160 | 761.1 | 170,215 | 0.563 | 5.255 | 5.817 |
| trips | PostgreSQL writes each row, nothing formatted | 17.652 | 30.651 | 865.3 | 164,215 | 0.483 | 4.621 | 5.104 |
| trips | PostgreSQL writes the whole list | 18.512 | 31.668 | 812.1 | 161,226 | 0.209 | 4.924 | 5.133 |
| trips | PostgreSQL writes the whole list, nothing formatted | 17.330 | 28.779 | 903.0 | 155,226 | 0.198 | 4.429 | 4.627 |
| trips | typed columns read, nothing written | 4.965 | 11.817 | 2,804.1 | 63,215 | 0.314 | 1.427 | 1.741 |
| text_integer | typed columns, encoder writes | 6.580 | 13.050 | 2,228.6 | 113,880 | 1.795 | 1.042 | 2.836 |
| text_integer | PostgreSQL writes each row | 18.091 | 29.848 | 830.6 | 184,880 | 0.492 | 4.815 | 5.307 |
| text_integer | PostgreSQL writes the whole list | 17.760 | 28.480 | 847.3 | 175,891 | 0.222 | 4.720 | 4.942 |
| text_integer | typed columns read, nothing written | 3.980 | 12.895 | 3,143.6 | 113,880 | 0.396 | 1.272 | 1.668 |
| money_time | typed columns, encoder writes | 11.123 | 18.708 | 1,407.6 | 157,815 | 2.836 | 1.831 | 4.667 |
| money_time | typed columns, encoder writes, decimals as numbers | 12.159 | 24.212 | 1,239.0 | 157,815 | 3.193 | 1.888 | 5.081 |
| money_time | PostgreSQL writes each row | 21.826 | 37.360 | 683.4 | 238,815 | 0.617 | 5.851 | 6.469 |
| money_time | PostgreSQL writes each row, nothing formatted | 21.256 | 30.504 | 745.4 | 232,815 | 0.594 | 5.365 | 5.959 |
| money_time | PostgreSQL writes the whole list | 23.052 | 31.135 | 708.7 | 229,826 | 0.265 | 5.643 | 5.907 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 20.129 | 31.526 | 766.2 | 223,826 | 0.267 | 5.217 | 5.484 |
| money_time | typed columns read, nothing written | 9.041 | 16.866 | 1,782.4 | 157,815 | 0.482 | 2.243 | 2.725 |

100,000 rows, 16 clients

| Read | Form | p50 ms | p95 ms | Requests/s | Sent by PostgreSQL, bytes | Provisa CPU ms | PostgreSQL CPU ms | CPU in all ms |
|---|---|---|---|---|---|---|---|---|
| text | typed columns, encoder writes | 1,173.509 | 1,872.092 | 12.7 | 29,500,000 | 267.438 | 234.649 | 502.087 |
| text | PostgreSQL writes each row | 2,557.266 | 3,082.805 | 6.1 | 33,200,000 | 48.888 | 648.743 | 697.631 |
| text | PostgreSQL writes the whole list | 2,179.543 | 3,073.033 | 6.1 | 32,300,011 | 30.592 | 652.096 | 682.687 |
| text | typed columns read, nothing written | 882.692 | 1,387.206 | 15.7 | 29,500,000 | 53.346 | 254.739 | 308.085 |
| integer | typed columns, encoder writes | 679.842 | 1,094.817 | 22.1 | 8,611,118 | 160.492 | 145.614 | 306.106 |
| integer | PostgreSQL writes each row | 1,234.949 | 2,033.910 | 9.9 | 10,711,118 | 19.376 | 398.855 | 418.232 |
| integer | PostgreSQL writes the whole list | 1,147.631 | 1,892.288 | 10.7 | 9,811,129 | 10.969 | 372.413 | 383.382 |
| integer | typed columns read, nothing written | 462.951 | 826.830 | 25.7 | 8,611,118 | 31.428 | 155.525 | 186.953 |
| decimal | typed columns, encoder writes | 1,188.835 | 1,684.184 | 12.6 | 10,210,924 | 238.584 | 254.660 | 493.244 |
| decimal | typed columns, encoder writes, decimals as numbers | 1,268.426 | 2,235.907 | 10.6 | 10,210,924 | 313.755 | 243.209 | 556.964 |
| decimal | PostgreSQL writes each row | 2,220.405 | 2,901.720 | 6.3 | 13,910,924 | 22.589 | 631.030 | 653.619 |
| decimal | PostgreSQL writes each row, nothing formatted | 2,325.652 | 2,799.099 | 7.2 | 12,310,924 | 22.956 | 551.035 | 573.991 |
| decimal | PostgreSQL writes the whole list | 2,244.254 | 3,435.326 | 6.8 | 13,010,935 | 14.058 | 587.404 | 601.462 |
| decimal | PostgreSQL writes the whole list, nothing formatted | 1,993.999 | 2,412.829 | 8.0 | 11,410,935 | 12.356 | 499.845 | 512.201 |
| decimal | typed columns read, nothing written | 988.815 | 1,234.665 | 15.7 | 10,210,924 | 34.898 | 253.857 | 288.755 |
| date | typed columns, encoder writes | 902.462 | 1,425.012 | 15.8 | 11,900,000 | 228.854 | 167.295 | 396.148 |
| date | PostgreSQL writes each row | 1,455.491 | 1,688.046 | 10.3 | 15,600,000 | 25.435 | 386.707 | 412.142 |
| date | PostgreSQL writes the whole list | 1,281.413 | 1,829.266 | 11.2 | 14,700,011 | 15.914 | 354.107 | 370.021 |
| date | typed columns read, nothing written | 663.071 | 939.489 | 20.5 | 11,900,000 | 37.675 | 194.465 | 232.140 |
| timestamptz | typed columns, encoder writes | 1,884.287 | 2,868.388 | 7.6 | 26,917,320 | 437.956 | 330.679 | 768.635 |
| timestamptz | PostgreSQL writes each row | 2,469.664 | 2,985.765 | 6.7 | 33,017,320 | 47.277 | 590.978 | 638.255 |
| timestamptz | PostgreSQL writes the whole list | 2,195.343 | 2,963.576 | 6.6 | 32,117,331 | 30.257 | 598.358 | 628.615 |
| timestamptz | typed columns read, nothing written | 1,368.765 | 1,523.148 | 11.3 | 26,917,320 | 60.066 | 353.688 | 413.754 |
| float | typed columns, encoder writes | 1,458.262 | 2,189.632 | 10.2 | 17,672,147 | 348.290 | 204.309 | 552.599 |
| float | PostgreSQL writes each row | 2,111.334 | 2,506.455 | 8.0 | 19,772,147 | 30.472 | 496.275 | 526.747 |
| float | PostgreSQL writes the whole list | 1,991.737 | 2,868.455 | 8.1 | 18,872,158 | 18.053 | 492.063 | 510.116 |
| float | typed columns read, nothing written | 910.525 | 1,219.462 | 17.4 | 17,672,147 | 45.184 | 228.632 | 273.815 |
| trips | typed columns, encoder writes | 764.639 | 1,148.845 | 19.5 | 6,533,169 | 182.163 | 165.251 | 347.414 |
| trips | typed columns, encoder writes, decimals as numbers | 824.913 | 1,317.083 | 17.5 | 6,533,169 | 205.065 | 148.860 | 353.925 |
| trips | PostgreSQL writes each row | 2,195.387 | 2,773.706 | 7.6 | 17,233,169 | 26.458 | 522.115 | 548.573 |
| trips | PostgreSQL writes each row, nothing formatted | 2,159.595 | 2,571.263 | 8.3 | 16,633,169 | 26.800 | 479.266 | 506.066 |
| trips | PostgreSQL writes the whole list | 2,138.637 | 2,953.470 | 7.5 | 16,333,180 | 18.283 | 529.453 | 547.736 |
| trips | PostgreSQL writes the whole list, nothing formatted | 1,959.867 | 2,161.211 | 8.4 | 15,733,180 | 17.524 | 473.694 | 491.218 |
| trips | typed columns read, nothing written | 597.111 | 768.389 | 23.8 | 6,533,169 | 28.981 | 167.670 | 196.651 |
| text_integer | typed columns, encoder writes | 862.302 | 1,314.629 | 17.4 | 11,589,494 | 192.362 | 179.973 | 372.336 |
| text_integer | PostgreSQL writes each row | 2,100.445 | 2,543.089 | 7.9 | 18,689,494 | 28.035 | 507.196 | 535.231 |
| text_integer | PostgreSQL writes the whole list | 2,175.183 | 2,761.506 | 7.9 | 17,789,505 | 19.221 | 501.991 | 521.212 |
| text_integer | typed columns read, nothing written | 640.769 | 1,015.697 | 21.6 | 11,589,494 | 34.499 | 183.927 | 218.426 |
| money_time | typed columns, encoder writes | 1,237.384 | 2,154.832 | 11.0 | 16,001,200 | 293.007 | 253.369 | 546.376 |
| money_time | typed columns, encoder writes, decimals as numbers | 1,384.963 | 2,138.256 | 10.3 | 16,001,200 | 327.673 | 252.507 | 580.180 |
| money_time | PostgreSQL writes each row | 2,176.707 | 2,986.649 | 6.6 | 24,101,200 | 33.461 | 605.278 | 638.739 |
| money_time | PostgreSQL writes each row, nothing formatted | 2,174.572 | 2,550.030 | 7.1 | 23,501,200 | 35.449 | 561.851 | 597.299 |
| money_time | PostgreSQL writes the whole list | 2,199.570 | 3,302.150 | 6.6 | 23,201,211 | 20.802 | 598.681 | 619.483 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 2,069.225 | 2,969.398 | 7.1 | 22,601,211 | 20.677 | 560.169 | 580.846 |
| money_time | typed columns read, nothing written | 1,004.833 | 1,325.816 | 14.6 | 16,001,200 | 44.098 | 273.667 | 317.764 |

Memory of one request

| Read | Form | Rows | PostgreSQL backend, MiB | Provisa, MiB |
|---|---|---|---|---|
| trips | typed columns, encoder writes | 100,000 | 4.1 | 48.3 |
| trips | typed columns, encoder writes, decimals as numbers | 100,000 | 4.1 | 48.0 |
| trips | PostgreSQL writes each row | 100,000 | 4.4 | 23.2 |
| trips | PostgreSQL writes each row, nothing formatted | 100,000 | 4.3 | 23.2 |
| trips | PostgreSQL writes the whole list | 100,000 | 62.7 | 46.4 |
| trips | PostgreSQL writes the whole list, nothing formatted | 100,000 | 60.4 | 45.0 |
| text_integer | typed columns, encoder writes | 100,000 | 4.3 | 50.0 |
| text_integer | PostgreSQL writes each row | 100,000 | 4.3 | 30.3 |
| text_integer | PostgreSQL writes the whole list | 100,000 | 68.2 | 65.2 |
| money_time | typed columns, encoder writes | 100,000 | 4.3 | 59.1 |
| money_time | typed columns, encoder writes, decimals as numbers | 100,000 | 4.3 | 58.8 |
| money_time | PostgreSQL writes each row | 100,000 | 4.3 | 34.7 |
| money_time | PostgreSQL writes each row, nothing formatted | 100,000 | 4.3 | 37.9 |
| money_time | PostgreSQL writes the whole list | 100,000 | 88.9 | 87.2 |
| money_time | PostgreSQL writes the whole list, nothing formatted | 100,000 | 86.6 | 83.9 |

Types whose text differs

| Type | Encoder | PostgreSQL | Same value |
|---|---|---|---|
| numeric | `[{"v":12.500}]` | `[{"v":"12.500"}]` | no |
| money | `[{"v":1234.50}]` | `[{"v":"$1,234.50"}]` | no |
| timetz | `[{"v":"09:05:07+02:00"}]` | `[{"v":"09:05:07+02"}]` | no |
| interval | `[{"v":"P1DT2H3M4S"}]` | `[{"v":"1 day 02:03:04"}]` | no |
| json | `[{"v":{"a":1.50,"b":[1,2]}}]` | `[{"v":{"a": 1.50, "b":[1, 2]}}]` | yes |
| jsonb | `[{"v":{"a":1.50,"b":[1,2]}}]` | `[{"v":{"a": 1.50, "b": [1, 2]}}]` | yes |
| numeric(12,2)[] | `[{"v":["1.50","2.00"]}]` | `[{"v":[1.50,2.00]}]` | no |

Over HTTP

| Product | Decimals as | Rows | Clients | p50 ms | p95 ms | Requests/s | Errors | Answer bytes | Product CPU ms | PostgreSQL CPU ms |
|---|---|---|---|---|---|---|---|---|---|---|
| Provisa | strings | 1 | 1 | 0.17 | 0.34 | 5,326.1 | 0 | 176 | 0.18 | 0.07 |
| Provisa | strings | 1 | 16 | 0.48 | 2.83 | 20,680.6 | 0 | 176 | 0.19 | 0.11 |
| Provisa | strings | 1,000 | 1 | 1.62 | 1.94 | 603.7 | 0 | 150,243 | 1.11 | 0.83 |
| Provisa | strings | 1,000 | 16 | 8.09 | 12.86 | 1,973.2 | 0 | 150,243 | 1.77 | 1.34 |
| Provisa | strings | 100,000 | 1 | 585.25 | 599.20 | 1.7 | 0 | 15,233,197 | 541.59 | 91.71 |
| Provisa | strings | 100,000 | 16 | 4,189.25 | 7,064.66 | 3.4 | 0 | 15,233,197 | 1,137.29 | 115.21 |
| Hasura v2 Community Edition | numbers | 1 | 1 | 0.95 | 1.20 | 1,026.5 | 0 | 177 | 0.74 | 0.12 |
| Hasura v2 Community Edition | numbers | 1 | 16 | 6.67 | 7.75 | 2,385.0 | 0 | 177 | 1.01 | 0.12 |
| Hasura v2 Community Edition | numbers | 1,000 | 1 | 4.36 | 4.80 | 227.2 | 0 | 155,239 | 1.44 | 2.95 |
| Hasura v2 Community Edition | numbers | 1,000 | 16 | 20.84 | 28.96 | 759.7 | 0 | 155,239 | 1.27 | 5.25 |
| Hasura v2 Community Edition | numbers | 100,000 | 1 | 255.86 | 261.55 | 3.9 | 0 | 15,733,193 | 25.44 | 245.37 |
| Hasura v2 Community Edition | numbers | 100,000 | 16 | 1,963.17 | 2,418.57 | 7.9 | 0 | 15,733,193 | 30.19 | 507.79 |
| Hasura v2 Community Edition | strings | 1 | 1 | 0.98 | 1.27 | 995.5 | 0 | 183 | 0.74 | 0.13 |
| Hasura v2 Community Edition | strings | 1 | 16 | 7.02 | 8.57 | 2,244.5 | 0 | 183 | 1.07 | 0.14 |
| Hasura v2 Community Edition | strings | 1,000 | 1 | 4.56 | 5.01 | 218.2 | 0 | 161,239 | 1.42 | 3.15 |
| Hasura v2 Community Edition | strings | 1,000 | 16 | 22.27 | 35.13 | 680.0 | 0 | 161,239 | 1.40 | 5.87 |
| Hasura v2 Community Edition | strings | 100,000 | 1 | 287.91 | 297.08 | 3.5 | 0 | 16,333,193 | 27.71 | 276.24 |
| Hasura v2 Community Edition | strings | 100,000 | 16 | 2,405.85 | 3,267.94 | 6.8 | 0 | 16,333,193 | 33.26 | 586.99 |
