# host-gate-lock

One heavy pre-push gate at a time on a machine. Source of truth: `src/py_ci_shared/host_gate_lock.py` and `host_load.py` in py-ci-shared;
the two modules here are byte-for-byte copies (a test keeps them equal).

Install once per machine, and nothing that reinstalls py-ci-shared can remove it:

    python -m pip install -e <py-ci-shared checkout>/packages/host_gate_lock

Use: `python -m host_gate_lock --label <name> --min-headroom-gib 30 -- <command>`; `python -m host_gate_lock --status` lists the queue.
