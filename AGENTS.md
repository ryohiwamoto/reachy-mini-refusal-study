# Scope And Safety

- Read README.md, docs/HANDOVER.md, and config/study_config.json before changing the research design.
- This repository is preparation code and design data, not a completed robot runner.
- Never connect to a robot, enable motors, move, speak, or record on import, status, validation, or tests.
- Real robot execution requires a separate explicit user instruction and validated safety checks.
- Keep requested multipliers, generated targets, sent commands, and observed states separate.
- Never label a target trajectory, cache reread, or synthetic fixture as fresh measured hardware data.
- Preserve run_id per take and the mapping from stimulus_id to the actual source clip/run.
- Do not infer antenna left/right order or coordinate/rotation conventions without checking the installed system.
- Do not overwrite the supplied design or silently replace its vectors with a fresh random generation.
- Keep NN as a formal comparator; do not silently change models, questions, sample counts, or data splits.
- The current primary model inputs are nine requested multipliers; observation-feature models need separate agreement.
- Participant data, actual runs, video/audio, credentials, local settings, and raw observations must stay out of Git.
- Do not import unrelated historical research files or other repositories into this public repository.
