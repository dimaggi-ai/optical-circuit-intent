# Validating optical bandwidth requests

[S] **SIMULATED · 2026-12-13.** The [intent compiler](../src/ocintent/intent.py)
takes a minimum path width in Gbit/s. For integration tests, use a
finite, nonnegative Python integer or float in `min_bw_gbps`. An omitted
field defaults to zero, which places no lower bound on width. Booleans,
strings, nulls, negative numbers, nonfinite floats and integers outside
the finite float range are invalid. The library raises `ValueError`.
The CLI exits with code 2 and emits no plan.

[S] The [same validation](../src/ocintent/intent.py) requires a positive,
finite duration in seconds for `hold_s` whenever supplied. Requests and
hold extensions require a duration. Fractional seconds are valid. For a
release, omit `hold_s` or use `null` as in a serialized empty duration.

[S] **Python compatibility.** The [numeric checks](../src/ocintent/intent.py)
require built-in `int` or `float` values for both fields.
[Revision 92f5f5a](https://github.com/dimaggi-ai/optical-circuit-intent/blob/92f5f5af01659ede82339bfcd659f2507e1b09b2/src/ocintent/intent.py#L108-L114)
accepted some NumPy scalars such as `numpy.float64(800)`. The current
interface rejects these and other subclasses. If a trusted numeric source
uses NumPy, check the scalar type and units before passing its Python value
with `.item()`. The compiler still checks the resulting number.

[S] [Circuit and endpoint identifiers](../src/ocintent/intent.py) require
nonempty printable strings without leading or trailing whitespace. Port
names such as `ocs-1/4` are valid. The optional `job_id` can be omitted or
set to the empty string. Only `failover-to` takes a non-null `replaces`
identifier. It must differ from `circuit_id` so teardown targets the old
path after verification of the new one.

[S] The [offline tests](../tests/test_bandwidth_inputs.py) exercise refusal,
recovery and propagation of an accepted width into the reservation and
verification steps. From the repository root run

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p test_bandwidth_inputs.py -v
PYTHONPATH=src python3 -m ocintent.cli compile examples/intent-request-800g.json --json
```

[J] Treat the compiled operations as a proposed plan. Actual link capacity
requires observations of the provisioned path. Qualify the workload's
scale-up domain, scale-out fabric and checkpoint path separately.
