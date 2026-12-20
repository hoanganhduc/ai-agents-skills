# Writing Style Schemas

These schemas define the machine-readable sidecars for the canonical writing
style system. They intentionally cover the fields needed for ID allocation,
installer propagation, workflow activation, traceability, and release gates.

`project-settings.schema.json` describes the per-project settings record that
Project Settings in `writing-style-settings.md` keeps outside the manuscript
repository. It is not a repository sidecar: each project's record lives under
`~/.local/share/ai-agents-skills/writing-projects/`.
