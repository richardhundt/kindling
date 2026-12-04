# 008 Tinderbox's `primitives.yaml` is not read by a YAML parser

class:      awkward
doing:      the import of a project's makeup (iteration 2, story step 1), whose first project is Tinderbox, from `docs/contributing/architecture/primitives.yaml`
expected:   a YAML file, as its name and its header say ("Tinderbox system primitives map"), that `yaml.safe_load` reads; the kernel reads its own deployment files with `safe_load` (`firebox/docs/kernel.md`, "Choices that Claude made").
got:        `yaml.scanner.ScannerError: mapping values are not allowed here in "<unicode string>", line 54, column 79: ... events. For a page in a browser:`. A `summary` is a plain scalar over several lines, and two of its lines end in a colon (54, "For a page in a browser:"; 170, "From outside:"), which YAML reads as a key. The header says "Nothing checks this file yet".
workaround: `src/kindling/makeup.py`, `Reader.text`, marked `# friction 008`: before the file is parsed, a `summary:` with nothing after it becomes `summary: >-`, so that its lines are one folded text. It changes nothing in a file that YAML reads already.
easier if:  the summaries written as `summary: >-` in Tinderbox's file, or a test that loads it.
