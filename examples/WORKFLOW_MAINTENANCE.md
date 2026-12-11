# Synthetic storefront maintenance case

This is planning data, not authorization to run the plan or to change a live shop.

- Cart: test and fix the two sides of the simulated 699,000 VND shipping threshold.
- Catalog: test and fix deterministic name sorting with an unchanged product set.
- Integrated check: run both fixture sets against the same combined revision, with no payment or order calls.

Run from the Factory checkout on Linux/POSIX with Python 3.10+:

```sh
python3 -B workflow_plan.py --request examples/workflow-request.json \
  --catalog examples/reuse-catalog.json \
  --catalog-sha256 24d176183cf673841b6b484c9aa119e37edda39e9095fab96ec6fccd3778ebdf \
  --resource-root .
```

This produces 8 planned nodes, including a combined exact-revision check and
human decision. Source paths/spec digests in the request are fixture metadata,
not proof the candidates exist. The catalog hash above is a sample pin; with
a different catalog, inspect and approve its contents before pinning it. Reuse
remains a recommendation, not an instruction to fetch, install or execute.
