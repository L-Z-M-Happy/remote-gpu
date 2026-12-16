---
name: remote-gpu
description: Run, inspect, or manage a user's workloads on a remote Linux server over SSH, including GPU experiments, project transfers, and datasets. Do not use for local-only work or provisioning infrastructure.
---

# Remote workloads over SSH

Adapt the operation to the user's request, project instructions, server policies, and available tools. Inspect the relevant project and existing remote configuration before choosing paths, a runtime, a transfer method, or commands. Reuse information and authorization already supplied for this project; ask only for a consequential choice that cannot be determined. Do not invent the host, remote paths, dataset sources, results, or job status. Work with an existing project layout and scheduler; do not impose a directory structure, environment manager, or framework.

## Access and environment

- Use the user's chosen host and existing SSH configuration. For a previously unknown host, verify its fingerprint through a trusted channel before accepting the host key or sending credentials. Keep passwords, private keys, and tokens out of commands, project files, and logs; use an interactive or private authentication mechanism.
- Check the remote OS, available tools, storage, permissions, and relevant server or scheduler policies as needed. Select an existing runtime or interpreter supported by the project and user's choices; Conda, virtual environments, containers, and system tools are all possible. Check compatibility when uncertain. Do not create or alter an environment or install system packages merely because sudo is available. Follow existing authorization and ask when the change requires it.
- Reuse project-specific connection or environment records when available, including an existing `.rgpu/config.json` or `.rgpu/server.md`. Treat a profile as potentially stale and verify consequential facts on the server. Record useful non-secret paths, choices, and job identifiers only when needed for continuity; do not require a particular state file or directory layout.

## Transfer code and data

- Determine the actual local and remote paths and the necessary file set. Inspect project instructions and exclusions, including relevant ignore files, but do not assume ignore rules detect every secret or dataset. Explicitly exclude credentials, unrelated private files, large outputs, and other material outside the requested scope. Account for symlinks, empty directories, permissions, and paths containing spaces where relevant.
- Choose a transfer tool supported by both endpoints. Before applying a sync, inspect its complete planned additions, overwrites, type changes, and deletions. Default to no remote deletion. Do not recursively remove a conflicting directory that contains excluded or unexamined content. Apply deletion, replacement of existing data, or adoption of an existing non-empty directory only within the user's authorized scope; inspect the actual affected paths first. Never sync over source files actively read by a running job; use a separate snapshot or wait for it to finish.
- For datasets, check source, access, local and remote free space, and existing destinations. Prefer a direct remote download when practical; otherwise download locally and transfer only after the download succeeds. Stage incomplete data separately and verify it before publishing or starting dependent work. Use an authoritative checksum or manifest when available; otherwise perform the strongest feasible completeness checks and state their limits. Do not overwrite an existing dataset without appropriate authorization, and retain useful partial data for retry.

## GPU and job execution

- For GPU work, inspect allocated devices and server policy, GPU model, free memory, utilization, and relevant competing processes before launch. Consider workload memory needs and other users; a free-memory snapshot alone does not reserve a GPU. Respect a user-selected device and any scheduler or container allocation, but still check for conflicts. If capacity or visibility is unclear, investigate or ask instead of claiming the GPU is available. Do not add GPU assumptions to CPU work.
- Use the server's scheduler when required; otherwise choose a suitable foreground or detached process. Derive the command, working directory, runtime, output and log locations from the project. Create a small task-specific runner or transfer worker only when useful, and check its quoting and failure handling before use.
- Record the actual scheduler job ID or PID, log path, and enough identity information to inspect the job later. Capture the exit status when feasible. A returned ID establishes submission, not successful completion; inspect actual status and logs before reporting a result. Before stopping a job, verify its identity and ownership using the scheduler or process details, accounting for PID reuse; do not stop unidentified work or another user's process.
- Keep working toward the requested outcome when a later step depends on a job or transfer: check completion at reasonable intervals or use an available persistent wait mechanism, and continue after verified success. Respect a request to return immediately or avoid monitoring. Report what is pending if the environment cannot continue monitoring; do not claim completion without evidence.
