"""No missing arms, no test retries, no accepting a hardware rejection as a test."""
import json
import os
import sys


def validate(needs, stage, number):
    previous = "pre_" + stage
    if number not in ("1", "2", "3") or needs[previous]["result"] != "success":
        raise ValueError
    if stage == "collect":
        wanted = roles = {"collect"}
    elif stage in ("first", "second"):
        full = {stage + "_full"}
        pair = {stage + "_zero", stage + "_one"}
        roles = full | pair
        wanted = full if (stage == "first") == (number != "2") else pair
    else:
        raise ValueError
    if set(needs) != {previous} | {f"{name}_{i}" for name in roles for i in (1, 2, 3)}:
        raise ValueError
    for name in roles:
        active = name in wanted
        for i in (1, 2, 3):
            row = needs[f"{name}_{i}"]
            if not active:
                if row["result"] != "skipped":
                    raise ValueError
                continue
            if row["result"] != "success":
                raise ValueError
            flag = row["outputs"]["eligibility"]
            if flag not in ("eligible", "ineligible"):
                raise ValueError
            active = flag == "ineligible"
        if active:
            raise ValueError


if __name__ == "__main__":
    try:
        validate(json.loads(os.environ["PREVIOUS"]), sys.argv[1], os.environ["ROUND"])
    except Exception:
        raise SystemExit("Invalid paired reservation sequence.") from None
