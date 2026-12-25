---
status: accepted
---

# Isolate CI lanes by what they compete for

A fresh pytest process is not a fresh Windows machine: Chromium still shares
the VM’s socket and process resources with scientific and packaging tests.
Use disposable GitHub-hosted workers for PR code, including installation.
Run Chromium on separate VMs, one disjoint shard per VM, with the locked
Playwright headless shell. Keep DOM snapshots as failure evidence
without the extra rendering work of screencast frames. Scale browser watchdog
deadlines for a slow CI machine.

Run all lanes concurrently on pull requests. A main branch push repeats the
test lanes unless its pull request already passed them on the same file tree,
with no commit missing from its base; the gate then names that run. Lint and
typecheck always run. If the lookup fails or the trees differ, every lane runs.

Never select tests by changed files or imports. Imports
alone cannot identify every reader of a workbook, a preset or a module loaded
in a subprocess. Partition the full suite by runtime and shard so that a
missed dependency cannot exclude a test.

Limit BLAS threads while xdist workers run ordinary tests on Linux. Run
Windows-only tests and serial builds in separate Windows pytest sessions.
The test gate requires every lane to succeed. Empty shards fail.

See the [testing guide](../agent/testing.md) for local commands.
