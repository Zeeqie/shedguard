"""Convert a CRD's openAPIV3Schema into a strict JSON schema file for kubeconform.

Usage: python scripts/crd-to-jsonschema.py <crd.yaml> <out_dir>
Writes <out_dir>/<kind lowercase>_<version>.json for every served version.
Strict = additionalProperties: false on every object that lists properties and does
not allow unknown fields, so kubeconform -strict also rejects typos inside CRs.
"""

import json
import sys
from pathlib import Path

import yaml


def strict(node):
    if isinstance(node, dict):
        node = {k: strict(v) for k, v in node.items()}
        if (
            "properties" in node
            and "additionalProperties" not in node
            and not node.get("x-kubernetes-preserve-unknown-fields")
        ):
            node["additionalProperties"] = False
        return node
    if isinstance(node, list):
        return [strict(v) for v in node]
    return node


def main(crd_path: str, out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for doc in yaml.safe_load_all(Path(crd_path).read_text()):
        if not doc or doc.get("kind") != "CustomResourceDefinition":
            continue
        kind = doc["spec"]["names"]["kind"].lower()
        for version in doc["spec"]["versions"]:
            if not version.get("served"):
                continue
            schema = strict(version["schema"]["openAPIV3Schema"])
            path = out / f"{kind}_{version['name']}.json"
            path.write_text(json.dumps(schema, indent=1, sort_keys=True) + "\n")
            print(path)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
