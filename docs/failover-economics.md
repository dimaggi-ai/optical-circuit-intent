# Optical Circuit Switch (OCS) Failover & Reconfiguration Economics

`ocintent.failover_economics` models whether an optical circuit switch
(`mems_3d_ocs` or `lc_wavelength_ocs`) avoids collective timeouts and
checkpoint rollbacks during spine or link faults on a coherent cluster, compared
against an `electrical_spine_baseline`.

All outputs carry `evidence_class="SIMULATED"`. Simulated outputs are not
measured telemetry and do not replace hardware qualification.

## Coherent-Cluster & Optical Link-Budget Gate

The evaluator enforces two distinct admission flags before reporting ratios:

1. **`optical_envelope_admitted`**:
   - Requires `single_coherent_site=True` (strict `bool`; multi-site inventory
     is refused).
   - Enforces `accelerators <= max_accelerators_per_fabric`,
     `scale_up_domain_size <= max_accelerators_per_fabric`, and
     `min_gang_accelerators <= accelerators` (all genuine `int`s).
   - For optical tiers (`has_optical_path=True`), refuses if
     `insertion_loss_db > max_optical_budget_db` or if insufficient spare radix
     ports drop surviving accelerators below `min_gang_accelerators`.
   - For `electrical_spine_baseline` (`has_optical_path=False`), optical
     insertion loss and optical spare-radix penalties are marked
     `not_applicable_electrical_spine`.
2. **`coherent_cluster_admitted`**:
   - `True` only when `optical_envelope_admitted` is `True` **and** a matching,
     qualified `UpstreamFabricQualification` (`fabric-qualification/v1`) binding
     is provided. Optical admission never implies full upstream qualification.

## Input Hygiene & Outputs

- `DatedAssumption`, `OcsSwitchProfile`, and `UpstreamFabricQualification`
  enforce canonical `YYYY-MM-DD` dates, reject future dates, and reject
  assumptions newer than `reference_date` unless
  `allow_retrospective_assumptions=True` is explicitly passed and flagged.
- Numeric inputs reject booleans, non-finite values (`NaN`, `Inf`), and
  subnormal/extreme magnitudes.
- Zero useful accelerator-hours return `cost_per_useful_accelerator_hour_usd=None`
  with `zero_useful_output_reason` (never `Infinity`).
- Reports expose a SHA-256 `input_digest`, an isolated `copy.deepcopy`
  `assumptions_snapshot`, and strict `json.dumps(..., allow_nan=False)` via
  `to_json()`.

## Quick Start (Clean Clone)

```python
from ocintent import (
    FailoverScenario,
    OcsSwitchProfile,
    OpticalFabricCluster,
    compare_failover_architectures,
)

cluster = OpticalFabricCluster(
    fabric_id="site-a-fab-1", single_coherent_site=True,
    accelerators=1024, max_accelerators_per_fabric=2048,
    scale_up_domain_size=64, min_gang_accelerators=512,
    active_optical_links=64, spare_radix_ports=8,
    failure_domains=("row-1", "row-2"),
)
mems = OcsSwitchProfile(
    profile_id="mems-3d-prestaged", switch_technology="mems_3d_ocs",
    reconfig_ms=20.0, insertion_loss_db=1.8, max_optical_budget_db=3.0,
    pre_staged_backup_paths=True, capex_per_spare_port_usd=2500.0,
    as_of="2026-11-15", source="optical-switch-datasheet-model",
    evidence_class="ASSUMPTION",
)
elec = OcsSwitchProfile(
    profile_id="electrical-spine-base", switch_technology="electrical_spine_baseline",
    reconfig_ms=5000.0, pre_staged_backup_paths=False,
    capex_per_spare_port_usd=0.0, as_of="2026-11-15",
    source="packet-spine-baseline-model", evidence_class="ASSUMPTION",
)
scenario = FailoverScenario(
    failed_links=2, annual_spine_faults=24.0, collective_timeout_ms=50.0,
    checkpoint_interval_minutes=30.0, rollback_recovery_minutes=15.0,
    hourly_cost_per_accelerator_usd=3.0, run_hours=8760.0,
)
print(compare_failover_architectures(cluster, (mems, elec), scenario, reference_date="2026-12-01").to_json())
```

## Verification

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -B -W error -m unittest discover -s tests -p test_failover_economics.py -v
```
