"""Print control data for the built-in synthetic examples only."""

from sys import argv

from .fixtures import vectors
from .validator import reconcile


def label(key):
    return f"{key.flow.stream}{key.seq}"


def main():
    if len(argv) != 1:
        raise SystemExit(2)
    print("case", "verdict", "steps", "tails:owners", "multiplicity", "consumed", "reasons", sep="\t")
    for name, batch in vectors():
        result = reconcile(batch)
        log = result.journal
        owners = [label(end) + ":" + ",".join(map(label, starts))
                  for end, starts in log.claims.items()]
        counts = [str(len(v)) for v in log.claims.values()]
        print(name, f"{result.stage}/{result.code}", " ".join(log.steps),
              " ".join(owners) or "-", ",".join(counts) or "-", len(log.consumed),
              ",".join(sorted(log.reasons)) or "-", sep="\t")


if __name__ == "__main__":
    main()
