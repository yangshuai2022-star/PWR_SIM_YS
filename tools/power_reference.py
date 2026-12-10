"""Return a curated public reference map; entirely local and read-only."""

import argparse
import json
from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "DC" / "reference" / "sources.json"


def load_index():
    return json.loads(INDEX.read_text(encoding="utf-8"))


def find_references(topic):
    index = load_index()
    if topic not in index["topics"]:
        raise ValueError(f"Unknown reference topic: {topic}")
    return {"topic": topic, "policy": index["policy"], "checked_on": index["checked_on"],
            "local_first": index["topics"][topic],
            "public_references": [s for s in index["sources"] if topic in s["topics"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topic", required=True, choices=sorted(load_index()["topics"]))
    args = parser.parse_args()
    print(json.dumps(find_references(args.topic), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
