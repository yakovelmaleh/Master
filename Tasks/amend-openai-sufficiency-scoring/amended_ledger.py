"""An explicit authority version fences every unamended runner."""

import amendment_policy as policy
from cloud_control import ControlError, ROOT
from protocol import PILOT, cell_key, digest, file_hash, read_json

SCHEMA = "azure-table-control-sufficiency-amended-v1"


class AmendedLedger(policy.numeric_runner.NumericLedger):
    def operations(self, run):
        values = super().operations(run)
        self.report_operations = values
        return values

    def _root(self):
        state, etag = self.store.get(ROOT)
        expected = getattr(self, "amendment", None)
        if (state is None or expected is None or state.get("schema") != SCHEMA
                or state.get("authority") != digest(self.binding) or state.get("storage") != self.plan
                or state.get("amendment_sha256") != digest(expected)
                or expected["run"] != self.run
                or self.store.get("sufficiency-amendment:" + self.run)[0] != expected):
            raise ControlError("Exact amended authority, run and installed policy are required.")
        recovery = self.store.get("inference-recovery:" + state["inference_recovery"])[0]
        if (recovery is None or digest(recovery) != state["inference_recovery"]
                or recovery["authority_sha256"] != digest(self.binding)
                or digest(state.get("quarantine")) != recovery["training_quarantine_sha256"]
                or (state.get("quarantine") and state["training"] != state["quarantine"]["operation"])
                or self.run == recovery["run"]):
            raise ControlError("Original recovery/quarantine must remain intact.")
        return state, etag

    def begin(self, run, name, amount, kind, request, recovery=False):
        target = self.target
        if target is None:
            raise ControlError("This stage cannot predict.")
        prefix = f"{target['split']}-{target['cell']}-"
        suffix = name[len(prefix):] if name.startswith(prefix) else ""
        if not suffix.isdigit() or not target["start"] <= int(suffix) < target["start"] + target["rows"]:
            raise ControlError("The authoritative next batch differs from the reviewed exact batch.")
        return super().begin(run, name, amount, kind, request, recovery)

    def record(self, run, name, value):
        if self.target is not None:
            target = self.target
            allowed = (f"batch-{target['split']}-{target['cell']}-{target['start']}",
                       f"{target['split']}-{target['cell']}")
            if name not in allowed:
                raise ControlError("Completion differs from the exact reviewed batch.")
        value["amendment_sha256"] = digest(self.amendment["manifest"])
        return super().record(run, name, value)

    def artifact(self, run, name):
        value = super().artifact(run, name)
        if name == "seal" and value is not None:
            if value.get("amendment_sha256") != digest(self.amendment["manifest"]):
                raise ControlError("Selection seal does not bind the scoring amendment.")
        return value

    def require_capacity(self, envelope):
        if self.review["stage"] != "preflight" or self.approval["scope"] != "full":
            raise ControlError("Only full preflight may use the exact remaining schedule.")
        smoke = {"study_sha256": self.study_hash, "base_deployment": self.approval["base_deployment"]}
        if self.artifact(self.run, "smoke") != smoke or read_json(self.root / "smoke.json") != smoke:
            raise ControlError("Verified completed smoke is required before deducting its capacity.")
        # Validate complete pilot row coverage before deducting any pilot jobs.
        for cell in PILOT:
            key = cell_key(*cell)
            value = self.artifact(self.run, "validation-" + key)
            directory = self.root / "validation" / key
            if (value is None or value != read_json(directory / "validation.json")
                    or value.get("amendment_sha256") != digest(self.amendment["manifest"])
                    or file_hash(directory / "scores.json") != value["scores_sha256"]):
                raise ControlError("Amended pilot completion is required.")
            _, rows = policy.evaluation.runner.partition(self.root, key, "validation")
            scores = read_json(directory / "scores.json")
            if [(r["row_id"], r["label"]) for r in rows] != [(r["row_id"], r["label"]) for r in scores]:
                raise ControlError("Pilot scores do not cover the frozen rows.")
            combined = []
            for batch in policy.batches(self.prepared, self.config):
                if batch["cell"] != key or batch["split"] != "validation":
                    continue
                marker = self.artifact(self.run, f"batch-validation-{key}-{batch['start']}")
                path = self.root / "batches/validation" / key / f"{batch['start']}.json"
                if (marker is None or marker["rows"] != batch["rows"] or marker["start"] != batch["start"]
                        or marker["scores_sha256"] != file_hash(path)):
                    raise ControlError("Pilot batch proof differs.")
                combined.extend(read_json(path))
            if combined != scores:
                raise ControlError("Pilot completion and batches disagree.")
        remaining = policy.schedule(self.prepared, self.config, after_pilot=True)
        super().require_capacity(remaining)
