"""Optical Circuit Switch (OCS) failover and reconfiguration economics on coherent clusters.

All modeled outputs carry ``evidence_class="SIMULATED"``. Optical envelope
admission (``optical_envelope_admitted``) is tracked separately from full
coherent-cluster admission (``coherent_cluster_admitted``), which requires a
matching, qualified upstream ``fabric-qualification/v1`` binding.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from dataclasses import dataclass, fields
from datetime import date, datetime, timezone
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = "optical-failover-economics/v1"
UPSTREAM_QUALIFICATION_SCHEMA = "fabric-qualification/v1"
MODEL_EVIDENCE_CLASS = "SIMULATED"

ALLOWED_EVIDENCE_CLASSES = frozenset({"EXTERNAL", "ASSUMPTION", "SIMULATED", "EMULATED-MEASURED"})
OPTICAL_SWITCH_TECHNOLOGIES = frozenset({"mems_3d_ocs", "lc_wavelength_ocs"})
SWITCH_TECHNOLOGIES = OPTICAL_SWITCH_TECHNOLOGIES | frozenset({"electrical_spine_baseline"})

CANONICAL_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOURS_PER_YEAR = 8_760.0
DEFAULT_AMORTIZATION_YEARS = 3.0
DEFAULT_OPTICAL_CONTROL_PLANE_OVERHEAD_MS = 50.0
NOT_APPLICABLE_ELECTRICAL_SPINE = "not_applicable_electrical_spine"

_MIN_NONZERO = 1e-9
_MAX_ACCEL = 1_048_576
_MAX_LINKS = 1_048_576
_MAX_RECONFIG_MS = 3_600_000.0
_MAX_OPTICAL_DB = 60.0


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _set(obj: Any, name: str, value: Any) -> None:
    object.__setattr__(obj, name, value)


def _req_str(value: Any, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a non-empty str")
    trimmed = value.strip()
    if not trimmed:
        raise ValueError(f"{name} must be a non-empty trimmed str")
    return trimmed


def _req_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a strict bool, got {type(value).__name__}")
    return value


def _req_int(value: Any, name: str, lo: int, hi: int) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be a genuine int, got {type(value).__name__}")
    if value < lo or value > hi:
        raise ValueError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _req_float(
    value: Any,
    name: str,
    lo: float,
    hi: float,
    *,
    allow_zero: bool = False,
    min_nonzero: float = _MIN_NONZERO,
) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a genuine int or float, got {type(value).__name__}")
    try:
        num = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} overflows IEEE-754 float") from exc
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite")
    if num == 0.0:
        if not allow_zero:
            raise ValueError(f"{name} must be positive")
    elif abs(num) < min_nonzero:
        raise ValueError(f"{name} magnitude {num!r} is below physical floor {min_nonzero}")
    if num < lo or num > hi:
        raise ValueError(f"{name} must be within [{lo}, {hi}], got {num!r}")
    return num


def _req_iso_date(value: Any, name: str, *, max_date: Optional[date] = None) -> Tuple[str, date]:
    if type(value) is not str or not CANONICAL_ISO_DATE_RE.match(value):
        raise ValueError(f"{name} must match canonical YYYY-MM-DD format, got {value!r}")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid calendar date: {value!r}") from exc
    ceiling = max_date if max_date is not None else _utc_today()
    if parsed > ceiling:
        raise ValueError(f"{name} {value!r} is in the future relative to {ceiling.isoformat()}")
    return value, parsed


def _req_evidence(value: Any, name: str = "evidence_class") -> str:
    cleaned = _req_str(value, name)
    if cleaned not in ALLOWED_EVIDENCE_CLASSES:
        allowed = ", ".join(sorted(ALLOWED_EVIDENCE_CLASSES))
        raise ValueError(f"{name} must be one of ({allowed}), got {cleaned!r}")
    return cleaned


def _check_freshness(
    as_of_dt: date,
    label: str,
    ref_dt: date,
    *,
    allow_retrospective: bool,
    retrospective_keys: list[str],
) -> None:
    if as_of_dt > ref_dt:
        if not allow_retrospective:
            raise ValueError(
                f"{label} as_of {as_of_dt.isoformat()} is newer than reference_date "
                f"{ref_dt.isoformat()}; pass allow_retrospective_assumptions=True to flag it"
            )
        retrospective_keys.append(label)


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _flat_to_dict(obj: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for f in fields(obj):
        val = getattr(obj, f.name)
        if isinstance(val, tuple):
            out[f.name] = [item.to_dict() if hasattr(item, "to_dict") else item for item in val]
        elif isinstance(val, dict):
            out[f.name] = copy.deepcopy(val)
        else:
            out[f.name] = val
    return out


@dataclass(frozen=True)
class DatedAssumption:
    """A dated numeric assumption with source provenance and evidence class."""

    value: float | int
    source: str
    as_of: str
    evidence_class: str

    def __post_init__(self) -> None:
        num = _req_float(self.value, "value", -1e12, 1e12, allow_zero=True)
        if type(self.value) is float:
            _set(self, "value", num)
        _set(self, "source", _req_str(self.source, "source"))
        _set(self, "as_of", _req_iso_date(self.as_of, "as_of")[0])
        _set(self, "evidence_class", _req_evidence(self.evidence_class))

    @property
    def as_of_date(self) -> date:
        return date.fromisoformat(self.as_of)

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)


@dataclass(frozen=True)
class UpstreamFabricQualification:
    """Typed binding to an upstream ``fabric-qualification/v1`` record."""

    qualification_id: str
    site_id: str
    fabric_id: str
    workload_id: str
    scale_up_domain_size: int
    scale_out_bw_gbps_per_accel: float
    storage_checkpoint_bw_gbps: float
    qualified_as_of: str
    evidence_class: str
    qualified: bool = True
    schema_version: str = UPSTREAM_QUALIFICATION_SCHEMA

    def __post_init__(self) -> None:
        for attr in ("qualification_id", "site_id", "fabric_id", "workload_id"):
            _set(self, attr, _req_str(getattr(self, attr), attr))
        _req_int(self.scale_up_domain_size, "scale_up_domain_size", 1, _MAX_ACCEL)
        _set(self, "scale_out_bw_gbps_per_accel", _req_float(self.scale_out_bw_gbps_per_accel, "scale_out_bw_gbps_per_accel", 1.0, 100_000.0))
        _set(self, "storage_checkpoint_bw_gbps", _req_float(self.storage_checkpoint_bw_gbps, "storage_checkpoint_bw_gbps", 1.0, 10_000_000.0))
        _set(self, "qualified_as_of", _req_iso_date(self.qualified_as_of, "qualified_as_of")[0])
        _set(self, "evidence_class", _req_evidence(self.evidence_class))
        _req_bool(self.qualified, "qualified")
        schema = _req_str(self.schema_version, "schema_version")
        if schema != UPSTREAM_QUALIFICATION_SCHEMA:
            raise ValueError(f"schema_version must be {UPSTREAM_QUALIFICATION_SCHEMA!r}, got {schema!r}")
        _set(self, "schema_version", schema)

    @property
    def qualified_as_of_date(self) -> date:
        return date.fromisoformat(self.qualified_as_of)

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)


@dataclass(frozen=True)
class OpticalFabricCluster:
    """Coherent cluster envelope and optical fabric topology for failover sizing."""

    fabric_id: str
    single_coherent_site: bool
    accelerators: int
    max_accelerators_per_fabric: int
    scale_up_domain_size: int
    min_gang_accelerators: int
    active_optical_links: int
    spare_radix_ports: int
    failure_domains: Tuple[str, ...]

    def __post_init__(self) -> None:
        _set(self, "fabric_id", _req_str(self.fabric_id, "fabric_id"))
        _req_bool(self.single_coherent_site, "single_coherent_site")
        for attr, lo, hi in (
            ("max_accelerators_per_fabric", 1, _MAX_ACCEL),
            ("accelerators", 1, _MAX_ACCEL),
            ("scale_up_domain_size", 1, _MAX_ACCEL),
            ("min_gang_accelerators", 1, _MAX_ACCEL),
            ("active_optical_links", 1, _MAX_LINKS),
            ("spare_radix_ports", 0, _MAX_LINKS),
        ):
            _req_int(getattr(self, attr), attr, lo, hi)
        if self.scale_up_domain_size > self.max_accelerators_per_fabric:
            raise ValueError(
                f"scale_up_domain_size ({self.scale_up_domain_size}) exceeds "
                f"max_accelerators_per_fabric ({self.max_accelerators_per_fabric})"
            )
        if self.accelerators > self.max_accelerators_per_fabric:
            raise ValueError(
                f"accelerators ({self.accelerators}) exceeds "
                f"max_accelerators_per_fabric ({self.max_accelerators_per_fabric})"
            )
        if self.min_gang_accelerators > self.accelerators:
            raise ValueError(
                f"min_gang_accelerators ({self.min_gang_accelerators}) exceeds "
                f"accelerators ({self.accelerators})"
            )
        if type(self.failure_domains) is not tuple or not self.failure_domains:
            raise ValueError("failure_domains must be a non-empty tuple of non-empty trimmed strs")
        cleaned = tuple(_req_str(d, f"failure_domains[{i}]") for i, d in enumerate(self.failure_domains))
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("failure_domains must not contain duplicates")
        _set(self, "failure_domains", cleaned)

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)


@dataclass(frozen=True)
class OcsSwitchProfile:
    """Switch profile for optical circuit switching or electrical spine baseline."""

    profile_id: str
    switch_technology: str
    reconfig_ms: float
    pre_staged_backup_paths: bool
    capex_per_spare_port_usd: float
    as_of: str
    source: str
    evidence_class: str
    insertion_loss_db: Optional[float] = None
    max_optical_budget_db: Optional[float] = None
    reactive_control_plane_overhead_ms: Optional[float] = None

    def __post_init__(self) -> None:
        _set(self, "profile_id", _req_str(self.profile_id, "profile_id"))
        tech = _req_str(self.switch_technology, "switch_technology")
        if tech not in SWITCH_TECHNOLOGIES:
            raise ValueError(f"switch_technology must be one of {sorted(SWITCH_TECHNOLOGIES)}, got {tech!r}")
        _set(self, "switch_technology", tech)
        _set(self, "reconfig_ms", _req_float(self.reconfig_ms, "reconfig_ms", 1e-3, _MAX_RECONFIG_MS))
        _req_bool(self.pre_staged_backup_paths, "pre_staged_backup_paths")
        _set(self, "capex_per_spare_port_usd", _req_float(self.capex_per_spare_port_usd, "capex_per_spare_port_usd", 0.0, 10_000_000.0, allow_zero=True, min_nonzero=1e-6))
        _set(self, "as_of", _req_iso_date(self.as_of, "as_of")[0])
        _set(self, "source", _req_str(self.source, "source"))
        _set(self, "evidence_class", _req_evidence(self.evidence_class))

        if self.has_optical_path and (self.insertion_loss_db is None or self.max_optical_budget_db is None):
            raise ValueError("insertion_loss_db and max_optical_budget_db are required for optical switch profiles")
        if self.insertion_loss_db is not None:
            _set(self, "insertion_loss_db", _req_float(self.insertion_loss_db, "insertion_loss_db", 0.0, _MAX_OPTICAL_DB, allow_zero=True, min_nonzero=1e-6))
        if self.max_optical_budget_db is not None:
            _set(self, "max_optical_budget_db", _req_float(self.max_optical_budget_db, "max_optical_budget_db", 0.1, _MAX_OPTICAL_DB))

        if self.reactive_control_plane_overhead_ms is None:
            _set(self, "reactive_control_plane_overhead_ms", DEFAULT_OPTICAL_CONTROL_PLANE_OVERHEAD_MS if self.has_optical_path else 0.0)
        else:
            _set(self, "reactive_control_plane_overhead_ms", _req_float(self.reactive_control_plane_overhead_ms, "reactive_control_plane_overhead_ms", 0.0, _MAX_RECONFIG_MS, allow_zero=True, min_nonzero=1e-6))

    @property
    def has_optical_path(self) -> bool:
        return self.switch_technology in OPTICAL_SWITCH_TECHNOLOGIES

    @property
    def as_of_date(self) -> date:
        return date.fromisoformat(self.as_of)

    def effective_reconfig_ms(self) -> float:
        if self.pre_staged_backup_paths:
            return self.reconfig_ms
        return self.reconfig_ms + (self.reactive_control_plane_overhead_ms or 0.0)

    def to_dict(self) -> Dict[str, Any]:
        data = _flat_to_dict(self)
        data["has_optical_path"] = self.has_optical_path
        return data


@dataclass(frozen=True)
class FailoverScenario:
    """Spine or optical link fault scenario and training economics parameters."""

    failed_links: int
    annual_spine_faults: float
    collective_timeout_ms: float
    checkpoint_interval_minutes: float
    rollback_recovery_minutes: float
    hourly_cost_per_accelerator_usd: float
    run_hours: float

    def __post_init__(self) -> None:
        _req_int(self.failed_links, "failed_links", 0, _MAX_LINKS)
        _set(self, "annual_spine_faults", _req_float(self.annual_spine_faults, "annual_spine_faults", 0.0, 10_000.0, allow_zero=True, min_nonzero=1e-6))
        _set(self, "collective_timeout_ms", _req_float(self.collective_timeout_ms, "collective_timeout_ms", 0.1, _MAX_RECONFIG_MS))
        _set(self, "checkpoint_interval_minutes", _req_float(self.checkpoint_interval_minutes, "checkpoint_interval_minutes", 0.1, 43_200.0))
        _set(self, "rollback_recovery_minutes", _req_float(self.rollback_recovery_minutes, "rollback_recovery_minutes", 0.0, 10_080.0, allow_zero=True, min_nonzero=1e-6))
        _set(self, "hourly_cost_per_accelerator_usd", _req_float(self.hourly_cost_per_accelerator_usd, "hourly_cost_per_accelerator_usd", 0.01, 10_000.0))
        _set(self, "run_hours", _req_float(self.run_hours, "run_hours", 0.1, 87_600.0))

    @property
    def rollback_hours_per_fault(self) -> float:
        return (0.5 * self.checkpoint_interval_minutes + self.rollback_recovery_minutes) / 60.0

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)


@dataclass(frozen=True)
class FailoverEconomicsReport:
    """SIMULATED failover economics and admission verdict for one switch profile."""

    schema_version: str
    evidence_class: str
    profile_id: str
    switch_technology: str
    has_optical_path: bool
    fabric_id: str
    optical_envelope_admitted: bool
    coherent_cluster_admitted: bool
    coherent_cluster_status: str
    optical_link_budget_status: str
    spare_radix_status: str
    refusal_reasons: Tuple[str, ...]
    raw_accelerators: int
    surviving_accelerators: int
    unrecovered_links: int
    effective_reconfig_ms: float
    avoids_collective_timeout: bool
    downtime_hours_per_fault: float
    saved_useful_accel_hours_per_fault: float
    annualized_goodput_gain_pp: float
    spare_radix_capex_usd: float
    annual_savings_usd: float
    payback_months: Optional[float]
    payback_unavailable_reason: Optional[str]
    raw_accelerator_hours: float
    useful_accelerator_hours: float
    cost_per_useful_accelerator_hour_usd: Optional[float]
    zero_useful_output_reason: Optional[str]
    reference_date: str
    retrospective_assumptions_used: bool
    retrospective_assumption_keys: Tuple[str, ...]
    input_digest: str
    assumptions_snapshot: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, allow_nan=False)


@dataclass(frozen=True)
class FailoverComparisonReport:
    """Side-by-side SIMULATED comparison of switch architectures on one cluster."""

    schema_version: str
    evidence_class: str
    fabric_id: str
    reference_date: str
    retrospective_assumptions_used: bool
    admitted_profile_ids: Tuple[str, ...]
    refused_profile_ids: Tuple[str, ...]
    lowest_cost_per_useful_accel_hour_profile_id: Optional[str]
    best_goodput_gain_profile_id: Optional[str]
    reports: Tuple[FailoverEconomicsReport, ...]
    input_digest: str

    def to_dict(self) -> Dict[str, Any]:
        return _flat_to_dict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, allow_nan=False)


def evaluate_failover_economics(
    cluster: OpticalFabricCluster,
    profile: OcsSwitchProfile,
    scenario: FailoverScenario,
    *,
    reference_date: Optional[str] = None,
    allow_retrospective_assumptions: bool = False,
    upstream_qualification: Optional[UpstreamFabricQualification] = None,
    dated_assumptions: Optional[Mapping[str, DatedAssumption]] = None,
    current_date: Optional[date] = None,
) -> FailoverEconomicsReport:
    """Evaluate optical failover and reconfiguration economics on a coherent cluster."""
    if not isinstance(cluster, OpticalFabricCluster):
        raise ValueError("cluster must be an OpticalFabricCluster")
    if not isinstance(profile, OcsSwitchProfile):
        raise ValueError("profile must be an OcsSwitchProfile")
    if not isinstance(scenario, FailoverScenario):
        raise ValueError("scenario must be a FailoverScenario")
    if upstream_qualification is not None and not isinstance(upstream_qualification, UpstreamFabricQualification):
        raise ValueError("upstream_qualification must be UpstreamFabricQualification or None")
    _req_bool(allow_retrospective_assumptions, "allow_retrospective_assumptions")

    today = current_date if current_date is not None else _utc_today()
    if type(today) is not date:
        raise ValueError("current_date must be a datetime.date")
    ref_str, ref_dt = (today.isoformat(), today) if reference_date is None else _req_iso_date(reference_date, "reference_date", max_date=today)

    retrospective_keys: list[str] = []
    if profile.as_of_date > today:
        raise ValueError(f"profile.as_of {profile.as_of!r} is in the future relative to {today.isoformat()}")
    _check_freshness(profile.as_of_date, f"profile:{profile.profile_id}", ref_dt, allow_retrospective=allow_retrospective_assumptions, retrospective_keys=retrospective_keys)

    if upstream_qualification is not None:
        if upstream_qualification.qualified_as_of_date > today:
            raise ValueError(f"upstream_qualification.qualified_as_of {upstream_qualification.qualified_as_of!r} is in the future relative to {today.isoformat()}")
        _check_freshness(upstream_qualification.qualified_as_of_date, f"upstream_qualification:{upstream_qualification.qualification_id}", ref_dt, allow_retrospective=allow_retrospective_assumptions, retrospective_keys=retrospective_keys)

    validated_assumptions: Dict[str, Dict[str, Any]] = {}
    if dated_assumptions is not None:
        if not isinstance(dated_assumptions, Mapping):
            raise ValueError("dated_assumptions must be a mapping of str -> DatedAssumption")
        for raw_key, assumption in sorted(dated_assumptions.items()):
            key = _req_str(raw_key, "dated_assumptions key")
            if not isinstance(assumption, DatedAssumption):
                raise ValueError(f"dated_assumptions[{key!r}] must be a DatedAssumption")
            if assumption.as_of_date > today:
                raise ValueError(f"dated_assumptions[{key!r}].as_of {assumption.as_of!r} is in the future relative to {today.isoformat()}")
            _check_freshness(assumption.as_of_date, f"assumption:{key}", ref_dt, allow_retrospective=allow_retrospective_assumptions, retrospective_keys=retrospective_keys)
            validated_assumptions[key] = assumption.to_dict()

    # 1. Coherent-cluster and optical link-budget gate.
    refusal_reasons: list[str] = []
    if not cluster.single_coherent_site:
        refusal_reasons.append("multi_site_inventory_refused: multi-site inventory is not one coherent fabric")
    if cluster.accelerators > cluster.max_accelerators_per_fabric:
        refusal_reasons.append(f"accelerators_exceed_fabric_cap: {cluster.accelerators} > {cluster.max_accelerators_per_fabric}")

    if profile.has_optical_path:
        assert profile.insertion_loss_db is not None and profile.max_optical_budget_db is not None
        if profile.insertion_loss_db > profile.max_optical_budget_db:
            optical_link_budget_status = "refused_insertion_loss_exceeds_budget"
            refusal_reasons.append(
                f"optical_link_budget_exceeded: insertion_loss_db={profile.insertion_loss_db} "
                f"> max_optical_budget_db={profile.max_optical_budget_db}"
            )
        else:
            optical_link_budget_status = "within_optical_budget"

        if cluster.spare_radix_ports >= scenario.failed_links:
            unrecovered_links = 0
            surviving_accelerators = cluster.accelerators
            spare_radix_status = "sufficient_spare_radix"
        else:
            unrecovered_links = min(scenario.failed_links - cluster.spare_radix_ports, cluster.active_optical_links)
            surviving_fraction = max(0.0, 1.0 - (unrecovered_links / cluster.active_optical_links))
            surviving_accelerators = int(math.floor(cluster.accelerators * surviving_fraction))
            if surviving_accelerators < cluster.min_gang_accelerators:
                spare_radix_status = "refused_surviving_below_min_gang"
                refusal_reasons.append(
                    f"insufficient_spare_radix_below_min_gang: surviving={surviving_accelerators} "
                    f"< min_gang_accelerators={cluster.min_gang_accelerators}"
                )
            else:
                spare_radix_status = "degraded_above_min_gang"
        spare_radix_capex_usd = float(cluster.spare_radix_ports) * profile.capex_per_spare_port_usd
    else:
        optical_link_budget_status = NOT_APPLICABLE_ELECTRICAL_SPINE
        spare_radix_status = NOT_APPLICABLE_ELECTRICAL_SPINE
        unrecovered_links = 0
        surviving_accelerators = cluster.accelerators
        spare_radix_capex_usd = 0.0

    optical_envelope_admitted = not refusal_reasons

    # 2. Separate upstream coherent-cluster qualification verdict.
    if not optical_envelope_admitted:
        coherent_cluster_admitted, coherent_cluster_status = False, "refused_optical_envelope_failed"
    elif upstream_qualification is None:
        coherent_cluster_admitted, coherent_cluster_status = False, "unqualified_missing_upstream_fabric_qualification"
    elif not upstream_qualification.qualified:
        coherent_cluster_admitted, coherent_cluster_status = False, "refused_upstream_qualification_not_qualified"
    elif upstream_qualification.fabric_id != cluster.fabric_id:
        coherent_cluster_admitted, coherent_cluster_status = False, "refused_upstream_fabric_id_mismatch"
    elif upstream_qualification.scale_up_domain_size != cluster.scale_up_domain_size:
        coherent_cluster_admitted, coherent_cluster_status = False, "refused_upstream_scale_up_domain_mismatch"
    else:
        coherent_cluster_admitted, coherent_cluster_status = True, "admitted_with_upstream_fabric_qualification"

    # 3. Failover timing and economics calculation (SIMULATED).
    eff_reconfig_ms = profile.effective_reconfig_ms()
    avoids_timeout = eff_reconfig_ms < scenario.collective_timeout_ms
    reconfig_hours = eff_reconfig_ms / 3_600_000.0
    rollback_hours = scenario.rollback_hours_per_fault
    downtime_hours_per_fault = reconfig_hours if (avoids_timeout and unrecovered_links == 0) else (reconfig_hours + rollback_hours)
    raw_accelerator_hours = float(cluster.accelerators) * scenario.run_hours

    if not optical_envelope_admitted:
        saved_useful_accel_hours_per_fault = 0.0
        annualized_goodput_gain_pp = 0.0
        annual_savings_usd = 0.0
        payback_months: Optional[float] = None
        payback_unavailable_reason: Optional[str] = "refused_optical_envelope"
        useful_accelerator_hours = 0.0
        cost_per_useful_accel_hour: Optional[float] = None
        zero_useful_output_reason: Optional[str] = "refused_optical_envelope: " + "; ".join(refusal_reasons)
    else:
        saved_hours_per_fault = rollback_hours - downtime_hours_per_fault
        degraded_loss = (cluster.accelerators - surviving_accelerators) * downtime_hours_per_fault
        saved_useful_accel_hours_per_fault = surviving_accelerators * saved_hours_per_fault - degraded_loss

        base_annual_dt = min(HOURS_PER_YEAR, scenario.annual_spine_faults * rollback_hours)
        prof_annual_dt = min(HOURS_PER_YEAR, scenario.annual_spine_faults * downtime_hours_per_fault)
        base_goodput = (HOURS_PER_YEAR - base_annual_dt) / HOURS_PER_YEAR
        prof_goodput = ((HOURS_PER_YEAR - prof_annual_dt) / HOURS_PER_YEAR) * (surviving_accelerators / cluster.accelerators)
        annualized_goodput_gain_pp = (prof_goodput - base_goodput) * 100.0
        annual_savings_usd = (prof_goodput - base_goodput) * HOURS_PER_YEAR * cluster.accelerators * scenario.hourly_cost_per_accelerator_usd

        if annual_savings_usd <= 0.0:
            payback_months, payback_unavailable_reason = None, "non_positive_annual_savings"
        elif spare_radix_capex_usd == 0.0:
            payback_months, payback_unavailable_reason = 0.0, None
        else:
            payback_months, payback_unavailable_reason = (spare_radix_capex_usd / annual_savings_usd) * 12.0, None

        faults_in_run = scenario.annual_spine_faults * (scenario.run_hours / HOURS_PER_YEAR)
        useful_run_hours = max(0.0, scenario.run_hours - min(scenario.run_hours, faults_in_run * downtime_hours_per_fault))
        useful_accelerator_hours = float(surviving_accelerators) * useful_run_hours

        total_run_cost_usd = (
            raw_accelerator_hours * scenario.hourly_cost_per_accelerator_usd
            + spare_radix_capex_usd * (scenario.run_hours / (DEFAULT_AMORTIZATION_YEARS * HOURS_PER_YEAR))
        )
        if useful_accelerator_hours <= 0.0:
            cost_per_useful_accel_hour, zero_useful_output_reason = None, "downtime_exhausted_run_window"
        else:
            cost_per_useful_accel_hour, zero_useful_output_reason = total_run_cost_usd / useful_accelerator_hours, None

    assumptions_snapshot: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "evidence_class": MODEL_EVIDENCE_CLASS,
        "reference_date": ref_str,
        "allow_retrospective_assumptions": allow_retrospective_assumptions,
        "amortization_years": DEFAULT_AMORTIZATION_YEARS,
        "cluster": cluster.to_dict(),
        "profile": profile.to_dict(),
        "scenario": scenario.to_dict(),
        "upstream_qualification": upstream_qualification.to_dict() if upstream_qualification is not None else None,
        "dated_assumptions": copy.deepcopy(validated_assumptions),
    }

    return FailoverEconomicsReport(
        schema_version=SCHEMA_VERSION,
        evidence_class=MODEL_EVIDENCE_CLASS,
        profile_id=profile.profile_id,
        switch_technology=profile.switch_technology,
        has_optical_path=profile.has_optical_path,
        fabric_id=cluster.fabric_id,
        optical_envelope_admitted=optical_envelope_admitted,
        coherent_cluster_admitted=coherent_cluster_admitted,
        coherent_cluster_status=coherent_cluster_status,
        optical_link_budget_status=optical_link_budget_status,
        spare_radix_status=spare_radix_status,
        refusal_reasons=tuple(refusal_reasons),
        raw_accelerators=cluster.accelerators,
        surviving_accelerators=surviving_accelerators,
        unrecovered_links=unrecovered_links,
        effective_reconfig_ms=eff_reconfig_ms,
        avoids_collective_timeout=avoids_timeout,
        downtime_hours_per_fault=downtime_hours_per_fault,
        saved_useful_accel_hours_per_fault=saved_useful_accel_hours_per_fault,
        annualized_goodput_gain_pp=annualized_goodput_gain_pp,
        spare_radix_capex_usd=spare_radix_capex_usd,
        annual_savings_usd=annual_savings_usd,
        payback_months=payback_months,
        payback_unavailable_reason=payback_unavailable_reason,
        raw_accelerator_hours=raw_accelerator_hours,
        useful_accelerator_hours=useful_accelerator_hours,
        cost_per_useful_accelerator_hour_usd=cost_per_useful_accel_hour,
        zero_useful_output_reason=zero_useful_output_reason,
        reference_date=ref_str,
        retrospective_assumptions_used=bool(retrospective_keys),
        retrospective_assumption_keys=tuple(retrospective_keys),
        input_digest=_canonical_sha256(assumptions_snapshot),
        assumptions_snapshot=copy.deepcopy(assumptions_snapshot),
    )


def compare_failover_architectures(
    cluster: OpticalFabricCluster,
    profiles: Sequence[OcsSwitchProfile],
    scenario: FailoverScenario,
    *,
    reference_date: Optional[str] = None,
    allow_retrospective_assumptions: bool = False,
    upstream_qualification: Optional[UpstreamFabricQualification] = None,
    dated_assumptions: Optional[Mapping[str, DatedAssumption]] = None,
    current_date: Optional[date] = None,
) -> FailoverComparisonReport:
    """Compare multiple switch architectures on the same coherent cluster and fault scenario."""
    if not isinstance(profiles, Sequence) or isinstance(profiles, (str, bytes)) or not profiles:
        raise ValueError("profiles must be a non-empty sequence of OcsSwitchProfile")
    seen_ids: set[str] = set()
    for prof in profiles:
        if not isinstance(prof, OcsSwitchProfile):
            raise ValueError("every item in profiles must be an OcsSwitchProfile")
        if prof.profile_id in seen_ids:
            raise ValueError(f"duplicate profile_id in profiles: {prof.profile_id!r}")
        seen_ids.add(prof.profile_id)

    reports = tuple(
        evaluate_failover_economics(
            cluster,
            prof,
            scenario,
            reference_date=reference_date,
            allow_retrospective_assumptions=allow_retrospective_assumptions,
            upstream_qualification=upstream_qualification,
            dated_assumptions=dated_assumptions,
            current_date=current_date,
        )
        for prof in profiles
    )
    admitted = tuple(r.profile_id for r in reports if r.optical_envelope_admitted)
    refused = tuple(r.profile_id for r in reports if not r.optical_envelope_admitted)

    cost_candidates = [r for r in reports if r.optical_envelope_admitted and r.cost_per_useful_accelerator_hour_usd is not None]
    lowest_cost_id = (
        min(cost_candidates, key=lambda r: (r.cost_per_useful_accelerator_hour_usd, -r.useful_accelerator_hours, r.profile_id)).profile_id
        if cost_candidates
        else None
    )
    goodput_candidates = [r for r in reports if r.optical_envelope_admitted]
    best_goodput_id = (
        max(goodput_candidates, key=lambda r: (r.annualized_goodput_gain_pp, r.profile_id)).profile_id
        if goodput_candidates
        else None
    )
    digest_payload = {
        "schema_version": SCHEMA_VERSION,
        "fabric_id": cluster.fabric_id,
        "reference_date": reports[0].reference_date,
        "report_digests": [r.input_digest for r in reports],
    }
    return FailoverComparisonReport(
        schema_version=SCHEMA_VERSION,
        evidence_class=MODEL_EVIDENCE_CLASS,
        fabric_id=cluster.fabric_id,
        reference_date=reports[0].reference_date,
        retrospective_assumptions_used=any(r.retrospective_assumptions_used for r in reports),
        admitted_profile_ids=admitted,
        refused_profile_ids=refused,
        lowest_cost_per_useful_accel_hour_profile_id=lowest_cost_id,
        best_goodput_gain_profile_id=best_goodput_id,
        reports=reports,
        input_digest=_canonical_sha256(digest_payload),
    )


__all__ = [
    "ALLOWED_EVIDENCE_CLASSES",
    "DEFAULT_AMORTIZATION_YEARS",
    "DEFAULT_OPTICAL_CONTROL_PLANE_OVERHEAD_MS",
    "HOURS_PER_YEAR",
    "MODEL_EVIDENCE_CLASS",
    "NOT_APPLICABLE_ELECTRICAL_SPINE",
    "OPTICAL_SWITCH_TECHNOLOGIES",
    "SCHEMA_VERSION",
    "SWITCH_TECHNOLOGIES",
    "UPSTREAM_QUALIFICATION_SCHEMA",
    "DatedAssumption",
    "FailoverComparisonReport",
    "FailoverEconomicsReport",
    "FailoverScenario",
    "OcsSwitchProfile",
    "OpticalFabricCluster",
    "UpstreamFabricQualification",
    "compare_failover_architectures",
    "evaluate_failover_economics",
]
