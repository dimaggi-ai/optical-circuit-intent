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
hold extensions require a duration. Fractional seconds are valid.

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
