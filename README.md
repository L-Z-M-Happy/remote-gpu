# remote-gpu

A skill for running and managing remote Linux workloads over SSH, including GPU experiments. The instructions are self-contained in [SKILL.md](SKILL.md); they adapt to the project's existing paths, runtime, transfer tools, and server scheduler.

The skill checks GPU capacity and competing work, previews synchronization effects, defaults to no remote deletion, verifies transferred datasets, and tracks actual job status. It can generate a small task-specific script when a workload needs one, but has no required bundled scripts.

To install, place this folder in the skills directory used by your agent. Existing project-specific `.rgpu` configuration can be reused; it is not required for new projects.

Licensed under [MIT](LICENSE).
