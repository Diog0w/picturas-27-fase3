---
name: picturas-phase3-integration
description: Rules and workflow for integrating production-ready polymorphic and video features into PictuRAS (v27.1, Phase 3).
---

# PictuRAS Phase 3 Integration Skill

Use this skill whenever adding, modifying, or validating features in the PictuRAS v27.1 repository (`picturas-27`).

## Architectural invariants

1. **Extend, do not copy Phase 1 MVPs.** Phase 1 submissions targeted the previous year's architecture. Every integrated feature must follow the current microservices architecture (`projects` orchestrator, RabbitMQ `picturas` direct exchange, `image_data` volume, `video_tool` single worker, SeaweedFS S3 via `imageStorageService`, and Next.js 15 frontend).
2. **Share polymorphic domain cores in `Tools/utils/`.** Tools that apply to both images and videos (`color_grade`, `blur_faces`) must keep validation and pixel processing in `Tools/utils/<feature>_core.py`, imported by both `Tools/<feature>/` and `Tools/video/effects.py`, guaranteeing visual parity and single-pass video execution.
3. **Resilient RabbitMQ image workers (`Tools/utils/worker.py`).** Never copy the legacy `ToolMSG`/`Rabbit_MQ` auto-ack pattern for new tools. New image workers must:
   - reconnect with exponential backoff on broker restarts,
   - use `prefetch_count=1` and manual `basic_ack` only after processing,
   - preserve `correlationId = messageId` and populate both `error.message` and `error.msg` on failures,
   - write outputs atomically via temp file + `os.replace`,
   - guard against decompression bombs (`MAX_IMAGE_PIXELS`) and emit structured JSON logs + health heartbeat.
4. **Defense-in-depth validation.** Validate tool parameters and pipeline constraints in:
   - frontend toolbar components (immediate feedback),
   - `projects/utils/video.js` (`validatePipeline`) on add, update, reorder, preview, and process,
   - Python worker cores before running FFmpeg or allocating heavy buffers.
5. **Profiles, quotas, and pipeline rules.**
   - Anonymous users cannot upload videos, add video-only tools, or use advanced AI tools (`blur_faces`) or Premium `.cube` LUTs.
   - `advanced_tool_num` counts non-video images only so polymorphic advanced tools are never double-charged alongside `videoOps`.
   - `extract_frames` stays unique and terminal; `silence_removal` is unique, video-only, and runs as an ordered stage in `video_processor.py`.
6. **Production readiness.** Parameterize all secrets and tuning variables via `${VAR:-default}` in `docker-compose.yaml` and document them in `.env.example`. Add container `healthcheck` and resource limits (`mem_limit`, `cpus`) for every added/updated worker.

## Verification checklist before committing

- Python unit & integration tests pass (`Tools/video/tests`, `Tools/color_grade/tests`, and `Tools/blur_faces/tests`), including regression tests for `trim`, `speed`, `subtitles`, and `extract_frames`.
- Node orchestrator tests pass (`node --test tests/*.test.js` inside `projects/`).
- `rabbitMQ/definitions.json` is valid JSON with queues and bindings for all new image tools.
- `docker-compose.yaml` parses cleanly (`docker compose config`) and has no new hardcoded secrets.
- `README.md`, `AGENTS.md`, and `AUTHORS.md` (crediting Phase 1 origin groups) are updated.
- Every commit has a small, focused scope and an English subject line under 72 characters.
