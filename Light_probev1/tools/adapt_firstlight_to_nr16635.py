"""Adapt a FirstLight 15.535 V4 checkpoint (e.g. hog26-specialist*.pt) to Light's NR16.635 code.

The tables of card / archetype / effect / mechanic / ability ids were re-indexed for NR16.635.
The mapping is read from the pair (original FirstLight General, Light's adapted General):
each row of the adapted table is found, unchanged, in the original table.  The same mapping is
then applied to the source checkpoint.  Rows that were new in NR16.635 take the source's mean row
when the General's new row was the mean, else the General's own new row.

Files are opened with weights_only=True (no code from the files is run).

usage: python tools/adapt_firstlight_to_nr16635.py ORIG_GENERAL.pt ADAPTED_GENERAL.pt SOURCE.pt OUT.pt
"""
import sys

import torch

RUNTIME_WIDTH = 21  # len(CARD_RUNTIME_FEATURE_NAMES) in Light's native_runner (16 in FirstLight 15.535)


def load(path):
    return torch.load(path, map_location="cpu", weights_only=True)


def main(orig_path, adapted_path, source_path, out_path):
    a, b, s = load(orig_path), load(adapted_path), load(source_path)
    if s["contract"]["catalog_ids"] != a["contract"]["catalog_ids"]:
        raise SystemExit("source catalog differs from the original General: mapping would be wrong")
    ma, mb, ms = a["model_state_dict"], b["model_state_dict"], s["model_state_dict"]
    tables = b["extra"]["nr16635_adaptation"]["tables"]
    out = dict(ms)
    report = {}
    for key in tables:
        A, B, S = ma[key], mb[key], ms[key]
        new_rows = torch.empty((B.shape[0],) + tuple(S.shape[1:]), dtype=S.dtype)
        mapped, fresh = 0, 0
        for i in range(B.shape[0]):
            hit = (A == B[i]).all(dim=1).nonzero().flatten().tolist()
            if hit:
                # several identical rows in A (untouched init): they must also be identical in S
                if len(hit) > 1 and not all(torch.equal(S[hit[0]], S[j]) for j in hit[1:]):
                    raise SystemExit(f"{key}: ambiguous row {i}")
                new_rows[i] = S[hit[0]]
                mapped += 1
            else:
                if torch.allclose(B[i], A.mean(0), atol=1e-5):
                    new_rows[i] = S.mean(0)
                else:
                    new_rows[i] = B[i]
                fresh += 1
        out[key] = new_rows
        report[key] = (A.shape[0], B.shape[0], mapped, fresh)
    for key in mb:
        if key not in out or out[key].shape != mb[key].shape:
            raise SystemExit(f"shape mismatch after adaptation: {key}")
    # Light's code reads 21 card runtime features: the 16 old ones first, then 5 about own plays in flight
    # (pending_*).  The source never saw them: their input columns get zero weight, so they change nothing.
    runtime_key = "card_token_encoder.runtime.0.weight"
    old_runtime = out[runtime_key]
    widened = torch.zeros(old_runtime.shape[0], RUNTIME_WIDTH, dtype=old_runtime.dtype)
    widened[:, : old_runtime.shape[1]] = old_runtime
    out[runtime_key] = widened
    result = {k: v for k, v in s.items() if k not in ("optimizer_state_dict", "scheduler_state_dict", "grad_scaler_state_dict")}
    result["model_state_dict"] = out
    result["contract"] = dict(s["contract"])
    result["contract"]["model_config"] = dict(b["contract"]["model_config"])
    result["contract"]["model_config"]["card_runtime_feature_dim"] = RUNTIME_WIDTH
    result["contract"]["catalog_ids"] = dict(b["contract"]["catalog_ids"])
    extra = dict(s.get("extra") or {})
    extra["nr16635_adaptation"] = {"source_checkpoint_id": s.get("checkpoint_id"), "mapping_from": b.get("checkpoint_id"), "tables": {k: list(v) for k, v in report.items()}}
    result["extra"] = extra
    torch.save(result, out_path)
    for k, v in report.items():
        print(f"{k}: {v[0]} -> {v[1]} (copied {v[2]}, new {v[3]})")
    print("written", out_path)


if __name__ == "__main__":
    main(*sys.argv[1:5])
