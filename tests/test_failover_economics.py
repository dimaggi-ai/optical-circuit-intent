"""Unit tests for optical circuit switch failover and reconfiguration economics."""

from __future__ import annotations

import json
import math
import unittest
from datetime import date, timedelta

from ocintent import (
    DatedAssumption,
    FailoverScenario,
    OcsSwitchProfile,
    OpticalFabricCluster,
    UpstreamFabricQualification,
    compare_failover_architectures,
    evaluate_failover_economics,
)
from ocintent.failover_economics import NOT_APPLICABLE_ELECTRICAL_SPINE

REF_DATE = "2026-12-01"
CURRENT_DATE = date(2026, 12, 26)


class IntSubclass(int):
    pass


class FloatSubclass(float):
    pass


def make_cluster(**over) -> OpticalFabricCluster:
    base = dict(
        fabric_id="site-a-fab-1",
        single_coherent_site=True,
        accelerators=1024,
        max_accelerators_per_fabric=2048,
        scale_up_domain_size=64,
        min_gang_accelerators=512,
        active_optical_links=64,
        spare_radix_ports=8,
        failure_domains=("row-1", "row-2"),
    )
    base.update(over)
    return OpticalFabricCluster(**base)


def make_mems(**over) -> OcsSwitchProfile:
    base = dict(
        profile_id="mems-3d-prestaged",
        switch_technology="mems_3d_ocs",
        reconfig_ms=20.0,
        insertion_loss_db=1.8,
        max_optical_budget_db=3.0,
        pre_staged_backup_paths=True,
        capex_per_spare_port_usd=2500.0,
        as_of="2026-11-15",
        source="optical-switch-datasheet-model",
        evidence_class="ASSUMPTION",
    )
    base.update(over)
    return OcsSwitchProfile(**base)


def make_electrical(**over) -> OcsSwitchProfile:
    base = dict(
        profile_id="electrical-spine-base",
        switch_technology="electrical_spine_baseline",
        reconfig_ms=5000.0,
        pre_staged_backup_paths=False,
        capex_per_spare_port_usd=0.0,
        as_of="2026-11-15",
        source="packet-spine-baseline-model",
        evidence_class="ASSUMPTION",
    )
    base.update(over)
    return OcsSwitchProfile(**base)


def make_scenario(**over) -> FailoverScenario:
    base = dict(
        failed_links=2,
        annual_spine_faults=24.0,
        collective_timeout_ms=50.0,
        checkpoint_interval_minutes=30.0,
        rollback_recovery_minutes=15.0,
        hourly_cost_per_accelerator_usd=3.0,
        run_hours=8760.0,
    )
    base.update(over)
    return FailoverScenario(**base)


def make_qual(**over) -> UpstreamFabricQualification:
    base = dict(
        qualification_id="fq-2026-001",
        site_id="site-a",
        fabric_id="site-a-fab-1",
        workload_id="pretrain-dense-70b",
        scale_up_domain_size=64,
        scale_out_bw_gbps_per_accel=400.0,
        storage_checkpoint_bw_gbps=1600.0,
        qualified_as_of="2026-11-20",
        evidence_class="SIMULATED",
    )
    base.update(over)
    return UpstreamFabricQualification(**base)


class FailoverEconomicsTests(unittest.TestCase):
    def test_mems_sub_timeout_failover_avoids_rollback_vs_electrical_baseline(self) -> None:
        mems, elec = make_mems(), make_electrical()
        comp = compare_failover_architectures(
            make_cluster(), (mems, elec), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        by_id = {r.profile_id: r for r in comp.reports}
        m, e = by_id[mems.profile_id], by_id[elec.profile_id]

        self.assertEqual(m.evidence_class, "SIMULATED")
        self.assertTrue(m.optical_envelope_admitted and m.avoids_collective_timeout)
        self.assertGreater(m.saved_useful_accel_hours_per_fault, 500.0)
        self.assertGreater(m.annualized_goodput_gain_pp, 0.0)
        assert m.payback_months is not None
        self.assertTrue(math.isfinite(m.payback_months) and m.payback_months > 0.0)

        self.assertTrue(e.optical_envelope_admitted and not e.has_optical_path and not e.avoids_collective_timeout)
        self.assertEqual(e.optical_link_budget_status, NOT_APPLICABLE_ELECTRICAL_SPINE)
        self.assertEqual(e.spare_radix_status, NOT_APPLICABLE_ELECTRICAL_SPINE)
        self.assertEqual(e.spare_radix_capex_usd, 0.0)
        self.assertIsNone(e.payback_months)
        self.assertEqual(e.payback_unavailable_reason, "non_positive_annual_savings")
        self.assertEqual(comp.best_goodput_gain_profile_id, mems.profile_id)
        self.assertEqual(comp.lowest_cost_per_useful_accel_hour_profile_id, mems.profile_id)
        json.dumps(comp.to_dict(), allow_nan=False)

    def test_reactive_unstaged_control_plane_trips_timeout(self) -> None:
        unstaged = make_mems(profile_id="mems-unstaged", reconfig_ms=20.0, pre_staged_backup_paths=False)
        rep = evaluate_failover_economics(
            make_cluster(), unstaged, make_scenario(collective_timeout_ms=50.0), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        self.assertEqual(rep.effective_reconfig_ms, 70.0)
        self.assertFalse(rep.avoids_collective_timeout)
        self.assertIsNone(rep.payback_months)

    def test_multisite_overcap_and_cluster_topology_refusals(self) -> None:
        rep = evaluate_failover_economics(
            make_cluster(single_coherent_site=False),
            make_mems(),
            make_scenario(),
            reference_date=REF_DATE,
            current_date=CURRENT_DATE,
            upstream_qualification=make_qual(),
        )
        self.assertFalse(rep.optical_envelope_admitted or rep.coherent_cluster_admitted)
        self.assertTrue(any("multi_site" in r for r in rep.refusal_reasons))
        self.assertIsNone(rep.cost_per_useful_accelerator_hour_usd)
        self.assertIsNotNone(rep.zero_useful_output_reason)

        for kwargs, pattern in (
            (dict(accelerators=4096, max_accelerators_per_fabric=2048), "max_accelerators_per_fabric"),
            (dict(scale_up_domain_size=4096, max_accelerators_per_fabric=2048), "scale_up_domain_size"),
            (dict(scale_up_domain_size=0.5), "genuine int"),
            (dict(accelerators=True), "genuine int"),
            (dict(spare_radix_ports=IntSubclass(4)), "genuine int"),
            (dict(failure_domains=(None,)), "failure_domains"),
            (dict(failure_domains=(" ",)), "failure_domains"),
            (dict(failure_domains=()), "failure_domains"),
            (dict(fabric_id="   "), "fabric_id"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, pattern):
                make_cluster(**kwargs)

    def test_optical_budget_exceeded_refused_for_ocs_inapplicable_for_electrical(self) -> None:
        ocs_rep = evaluate_failover_economics(
            make_cluster(), make_mems(insertion_loss_db=4.2, max_optical_budget_db=3.0), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        elec_rep = evaluate_failover_economics(
            make_cluster(), make_electrical(insertion_loss_db=4.2, max_optical_budget_db=3.0), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        self.assertFalse(ocs_rep.optical_envelope_admitted or ocs_rep.coherent_cluster_admitted)
        self.assertEqual(ocs_rep.optical_link_budget_status, "refused_insertion_loss_exceeds_budget")
        self.assertIsNone(ocs_rep.cost_per_useful_accelerator_hour_usd)
        self.assertTrue(elec_rep.optical_envelope_admitted)
        self.assertEqual(elec_rep.optical_link_budget_status, NOT_APPLICABLE_ELECTRICAL_SPINE)
        self.assertEqual(elec_rep.spare_radix_status, NOT_APPLICABLE_ELECTRICAL_SPINE)

    def test_insufficient_spare_radix_breaking_min_gang_refused(self) -> None:
        cluster = make_cluster(accelerators=1024, min_gang_accelerators=768, active_optical_links=16, spare_radix_ports=2)
        rep = evaluate_failover_economics(
            cluster, make_mems(), make_scenario(failed_links=8), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        self.assertFalse(rep.optical_envelope_admitted)
        self.assertEqual(rep.surviving_accelerators, 640)
        self.assertEqual(rep.spare_radix_status, "refused_surviving_below_min_gang")
        self.assertIsNone(rep.cost_per_useful_accelerator_hour_usd)

    def test_optical_envelope_separated_from_coherent_cluster_qualification(self) -> None:
        cases = (
            (None, False, "unqualified_missing_upstream_fabric_qualification"),
            (make_qual(fabric_id="other-fabric"), False, "refused_upstream_fabric_id_mismatch"),
            (make_qual(qualified=False), False, "refused_upstream_qualification_not_qualified"),
            (make_qual(scale_up_domain_size=32), False, "refused_upstream_scale_up_domain_mismatch"),
            (make_qual(), True, "admitted_with_upstream_fabric_qualification"),
        )
        for qual, expected_coherent, expected_status in cases:
            with self.subTest(status=expected_status):
                rep = evaluate_failover_economics(
                    make_cluster(), make_mems(), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE, upstream_qualification=qual
                )
                self.assertTrue(rep.optical_envelope_admitted)
                self.assertEqual(rep.coherent_cluster_admitted, expected_coherent)
                self.assertEqual(rep.coherent_cluster_status, expected_status)

    def test_strict_bool_rejects_strings_and_ints(self) -> None:
        for bad in ("false", "true", 0, 1, None):
            with self.assertRaisesRegex(ValueError, "single_coherent_site"):
                make_cluster(single_coherent_site=bad)
            with self.assertRaisesRegex(ValueError, "pre_staged_backup_paths"):
                make_mems(pre_staged_backup_paths=bad)

    def test_canonical_dates_future_and_retrospective_checks(self) -> None:
        future_iso = (date.today() + timedelta(days=30)).isoformat()
        for bad_kwargs, pattern in (
            (dict(as_of="2026-W23-1"), "YYYY-MM-DD"),
            (dict(as_of="2026-02-30"), "valid calendar date"),
            (dict(as_of=future_iso), "future"),
            (dict(evidence_class="VERIFIED"), "evidence_class"),
            (dict(source="   "), "source"),
        ):
            params = dict(value=20.0, source="datasheet", as_of="2026-11-01", evidence_class="EXTERNAL")
            params.update(bad_kwargs)
            with self.subTest(bad_kwargs=bad_kwargs), self.assertRaisesRegex(ValueError, pattern):
                DatedAssumption(**params)

        newer = DatedAssumption(value=2500.0, source="late-dec-quote", as_of="2026-12-15", evidence_class="EXTERNAL")
        with self.assertRaisesRegex(ValueError, "allow_retrospective_assumptions"):
            evaluate_failover_economics(
                make_cluster(), make_mems(), make_scenario(), reference_date="2026-12-01", current_date=CURRENT_DATE, dated_assumptions={"port_quote": newer}
            )
        rep = evaluate_failover_economics(
            make_cluster(), make_mems(), make_scenario(), reference_date="2026-12-01", allow_retrospective_assumptions=True, current_date=CURRENT_DATE, dated_assumptions={"port_quote": newer}
        )
        self.assertTrue(rep.retrospective_assumptions_used)
        self.assertIn("assumption:port_quote", rep.retrospective_assumption_keys)

    def test_extreme_subnormal_and_non_finite_inputs_raise_value_error(self) -> None:
        for val in (1e-309, 5e-324, 1e308, math.nan, math.inf, -math.inf, True, FloatSubclass(1.5)):
            with self.subTest(val=repr(val)):
                with self.assertRaises(ValueError):
                    DatedAssumption(value=val, source="probe", as_of="2026-11-01", evidence_class="ASSUMPTION")
                with self.assertRaises(ValueError):
                    make_mems(reconfig_ms=val)
                with self.assertRaises(ValueError):
                    make_scenario(hourly_cost_per_accelerator_usd=val)

    def test_zero_useful_output_returns_none_and_serializes_without_nan_or_inf(self) -> None:
        rep = evaluate_failover_economics(
            make_cluster(),
            make_electrical(),
            make_scenario(annual_spine_faults=9000.0, checkpoint_interval_minutes=120.0, rollback_recovery_minutes=60.0, run_hours=100.0),
            reference_date=REF_DATE,
            current_date=CURRENT_DATE,
        )
        self.assertTrue(rep.optical_envelope_admitted)
        self.assertEqual(rep.useful_accelerator_hours, 0.0)
        self.assertIsNone(rep.cost_per_useful_accelerator_hour_usd)
        self.assertEqual(rep.zero_useful_output_reason, "downtime_exhausted_run_window")
        self.assertIsNone(json.loads(rep.to_json())["cost_per_useful_accelerator_hour_usd"])

    def test_report_assumptions_snapshot_mutation_isolation(self) -> None:
        assumptions = {"optic_quote": DatedAssumption(value=2500.0, source="vendor-sheet", as_of="2026-11-10", evidence_class="EXTERNAL")}
        rep1 = evaluate_failover_economics(make_cluster(), make_mems(), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE, dated_assumptions=assumptions)
        rep1.assumptions_snapshot["cluster"]["accelerators"] = 999_999
        rep1.assumptions_snapshot["dated_assumptions"]["optic_quote"]["value"] = -1.0
        d1 = rep1.to_dict()
        d1["assumptions_snapshot"]["profile"]["reconfig_ms"] = 9999.0

        rep2 = evaluate_failover_economics(make_cluster(), make_mems(), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE, dated_assumptions=assumptions)
        self.assertEqual(rep2.input_digest, rep1.input_digest)
        self.assertEqual(rep2.assumptions_snapshot["cluster"]["accelerators"], 1024)
        self.assertEqual(rep2.assumptions_snapshot["dated_assumptions"]["optic_quote"]["value"], 2500.0)

    def test_degraded_spare_radix_above_min_gang_and_lc_ocs_comparison(self) -> None:
        cluster = make_cluster(accelerators=1024, min_gang_accelerators=512, active_optical_links=16, spare_radix_ports=2)
        lc_ocs = make_mems(profile_id="lc-wavelength-ocs", switch_technology="lc_wavelength_ocs", reconfig_ms=10.0, insertion_loss_db=2.2, max_optical_budget_db=3.0)
        rep = evaluate_failover_economics(cluster, lc_ocs, make_scenario(failed_links=4), reference_date=REF_DATE, current_date=CURRENT_DATE)
        self.assertTrue(rep.optical_envelope_admitted)
        self.assertEqual(rep.surviving_accelerators, 896)
        self.assertEqual(rep.spare_radix_status, "degraded_above_min_gang")
        self.assertIsNone(rep.payback_months)

        all_refused = compare_failover_architectures(
            make_cluster(single_coherent_site=False), (lc_ocs, make_electrical()), make_scenario(), reference_date=REF_DATE, current_date=CURRENT_DATE
        )
        self.assertEqual(all_refused.admitted_profile_ids, ())
        self.assertIsNone(all_refused.lowest_cost_per_useful_accel_hour_profile_id)
        self.assertIsNone(all_refused.best_goodput_gain_profile_id)
        json.loads(all_refused.to_json())


if __name__ == "__main__":
    unittest.main()
