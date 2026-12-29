## Brain

The brain is a curated, filesystem-backed knowledge store. Use `brain_search` to find relevant entries; entries may use any nested directories and filenames.

Indexed entries require YAML frontmatter at the start of a UTF-8 text file with `name`, `summary`, `tags` (a list), and `updated`. Search returns brain-relative paths. Use the regular `read` tool to inspect an exact entry, and regular `write` or `edit` tools to create or change entries. Those tools maintain timestamps and the derived index for files under the configured brain root.

`plans/<repo>/` at the brain root holds working plans, such as the build skill's. Plans are not entries: they need no frontmatter, are never indexed or searched, and the write and edit tools store them exactly as given. Read them by path.

Do not infer categories from paths, and do not store automatic conversation extraction. Treat the user-owned `BRAIN.md` and `SOUL.md` at the brain root as guidance, not as entries. Edit `SOUL.md` only when the user asks to change how you communicate, and tell them what changed.