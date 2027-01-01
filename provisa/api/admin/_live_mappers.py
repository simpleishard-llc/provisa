# Copyright (c) 2026 Kenneth Stott
# Canary: 4b6b9c56-68fd-47f8-be86-c55348492b7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin GraphQL input → core live-config model mapping (REQ-565, REQ-813)."""

from __future__ import annotations


def table_model_from_input(inp, columns, alias):  # REQ-929, REQ-982
    """Convert a TableInput into a core Table model — shared by register/update (identical but for
    ``alias``, which the caller resolves). Keeps the change-detection axes (change_signal, probe_query,
    probe_type, watermark_column) mapped in one place."""
    from provisa.api.admin._left_out import register_left_out
    from provisa.core.models import Table as TableModel
    from provisa.core.models import UniqueConstraint as UniqueConstraintModel
    from provisa.core.models import ViewMetricsSpec

    # An update has put what it leaves out on the input by here (_left_out.keep_left_out); what is
    # still left out is a registration's, which starts from a new table's settings.
    register_left_out(inp)
    view_metrics = getattr(inp, "view_metrics", None)
    if view_metrics is not None:
        # REQ-1318: a view is defined EITHER by free-hand SQL or by a metric spec, never both —
        # the spec is the source of truth and the server generates the SQL from it.
        if inp.view_sql:
            raise ValueError(
                "view_sql and view_metrics are mutually exclusive: a metric-composed "
                "view's SQL is generated from the spec"
            )
        view_metrics = ViewMetricsSpec(
            metrics=list(view_metrics.metrics),
            dimensions=list(view_metrics.dimensions),
            filters=list(view_metrics.filters),
        )

    unique_constraints = [
        UniqueConstraintModel(name=uc.name, columns=list(uc.columns))
        for uc in getattr(inp, "unique_constraints", [])
    ]  # REQ-1093

    return TableModel(
        source_id=inp.source_id,
        domain_id=inp.domain_id,
        schema_name=inp.schema_name,
        table_name=inp.table_name,
        alias=alias,
        description=inp.description,
        columns=columns,
        unique_constraints=unique_constraints,  # REQ-1093
        computed_columns=computed_columns_from_input(inp),  # REQ-2378
        watermark_column=inp.watermark_column,
        change_signal=inp.change_signal,
        probe_query=inp.probe_query,
        probe_type=inp.probe_type,
        freshness_command=inp.freshness_command,  # REQ-858
        load_protected=inp.load_protected,  # REQ-1141
        off_peak_window=inp.off_peak_window,  # REQ-1141
        off_peak_tz=inp.off_peak_tz,  # REQ-1141
        view_sql=inp.view_sql or None,
        dq_contract=inp.dq_contract or None,  # REQ-1443
        profiler_source_id=inp.profiler_source_id or None,  # REQ-1934
        query_template=getattr(inp, "query_template", None) or None,  # REQ-1670
        file_glob=getattr(inp, "file_glob", None) or None,  # REQ-788
        source_file_column=getattr(inp, "source_file_column", None) or None,  # REQ-788
        import_set=getattr(inp, "import_set", None) or None,  # REQ-1954
        arguments=dict(inp.arguments or {}),  # REQ-2061
        landing_filter=inp.landing_filter or None,  # REQ-2062
        read_wait=inp.read_wait,  # REQ-2224
        freshness_gate=inp.freshness_gate,  # REQ-860
        view_metrics=view_metrics,  # REQ-1318
        materialize=inp.materialize,
        mv_refresh_interval=inp.mv_refresh_interval,
        mv_debounce_quiet=inp.mv_debounce_quiet,  # REQ-963
        mv_debounce_max_delay=inp.mv_debounce_max_delay,  # REQ-963
        push_debounce_quiet=inp.push_debounce_quiet,  # REQ-1733
        push_debounce_max_delay=inp.push_debounce_max_delay,  # REQ-1733
        mv_consistency=inp.mv_consistency,  # REQ-879
        mv_preprocess=inp.mv_preprocess,  # REQ-957
        mv_hold_on_failing_checks=inp.mv_hold_on_failing_checks,  # REQ-2133
        business_key=list(inp.business_key),  # REQ-2109
        valid_time=inp.valid_time,  # REQ-2109
        recorded_time=inp.recorded_time,  # REQ-2109
        mv_persist=inp.mv_persist,  # REQ-965
        mv_primary_key=list(inp.mv_primary_key),  # REQ-970
        mv_incremental=inp.mv_incremental,  # REQ-969
        mv_rebuild_every=inp.mv_rebuild_every,  # REQ-2249
        mv_calendar=inp.mv_calendar,  # REQ-962
        mv_grain=inp.mv_grain,  # REQ-962/1168
        mv_allowed_lateness=inp.mv_allowed_lateness,  # REQ-961
        mv_expected_events=inp.mv_expected_events,  # REQ-961
        mv_business_day_grain=inp.mv_business_day_grain,  # REQ-962
        modeling_role=inp.modeling_role,  # REQ-1320
        modeling_history=inp.modeling_history,  # REQ-1320
        enable_aggregates=inp.enable_aggregates,
        enable_group_by=inp.enable_group_by,
        live=live_model_from_input(inp.live),
        delta=delta_model_from_input(getattr(inp, "delta", None)),
    )


def computed_columns_from_input(inp):  # REQ-2378
    """The computed columns a TableInput carries: none when it leaves them out (an update has put
    the stored ones on it first, update_table); a null is refused by name."""
    import strawberry

    from provisa.core.models import ComputedColumn

    given = getattr(inp, "computed_columns", strawberry.UNSET)
    if given is strawberry.UNSET:
        return []
    if given is None:
        raise ValueError(
            f"table {inp.table_name!r}: computedColumns is null; send [] to declare none"
        )
    return [ComputedColumn(name=c.name, expression=c.expression) for c in given]


def delta_model_from_input(inp):  # REQ-874
    """Convert a DeltaConfigInput into a DeltaConfig model (None when unset)."""
    if inp is None:
        return None
    from provisa.core.models import DeltaConfig

    return DeltaConfig(
        query=inp.query,
        apply=inp.apply,
        deletes=inp.deletes,
        tombstone_column=inp.tombstone_column,
        rebuild_every=inp.rebuild_every,
    )


def live_model_from_input(inp):  # REQ-565, REQ-813
    """Convert a LiveDeliveryConfigInput into a LiveDeliveryConfig model (None when unset)."""
    if inp is None:
        return None
    from provisa.core.models import LiveDeliveryConfig, LiveKafkaParams, LiveOutputConfig

    return LiveDeliveryConfig(
        strategy=inp.strategy,
        watermark_column=inp.watermark_column,
        poll_interval=inp.poll_interval,
        kafka=(
            LiveKafkaParams(
                topic=inp.kafka.topic,
                format=inp.kafka.format,
                key_column=inp.kafka.key_column,
                landing_time_column=inp.kafka.landing_time_column,
            )
            if inp.kafka is not None
            else None
        ),
        query_id=inp.query_id,
        outputs=[
            LiveOutputConfig(
                type=o.type,
                topic=o.topic,
                key_column=o.key_column,
                bootstrap_servers=o.bootstrap_servers,
                role=o.role,
            )
            for o in inp.outputs
        ],
    )
