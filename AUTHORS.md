# PictuRAS Authors

PictuRAS is a cumulative effort of several generations of students of _Requisitos e Arquitetura
de Software_ at the **University of Minho**. Please keep this file growing rather than
replacing it: add a new section for each new generation or contribution.

## Original authors — Group A, 2024/2025

The initial design and implementation:

- **PG55926** — Carlos Alberto Ribeiro
- **PG55932** — Diogo Cardoso Ferreira
- **PG55934** — Diogo Gomes Matos
- **PG55946** — Guilherme João Fernandes Barbosa
- **PG57558** — João Henrique Costa Ferreira
- **PG55958** — João Manuel Matos Fernandes
- **PG55969** — José Filipe Ribeiro Rodrigues
- **PG55973** — Juciano Gomes Farias Junior
- **PG55989** — Nuno Ricardo Silva Gomes

## Evolution — Group PL3-G, 2025/2026

Contributed HTTPS/TLS termination, encryption at rest and field-level encryption, automated
database backups, the generative expand tool with its local mock, third-party watermark tool
integration, and assorted frontend and service improvements:

- **PG60259** — Gabriel Veloso Antunes
- **PG60263** — Guilherme Pinto Pinho
- **PG60284** — Miguel Freixo Machado
- **PG61515** — Diogo Miguel Pinto
- **PG61534** — Mariana Miguel Pinto

## Video support — Group PL1-G4, 2026/2027

Contributed video support as an MVP: video upload with validation and per-plan limits, the
`video_tool` ffmpeg worker, the video-only `trim` and `speed` tools, and the frontend for video
upload, playback and editing:

- **PG61468** — José Nuno Fernandes do Vale Taveira Campelo
- **PG62409** — Martim Pereira Ribeiro
- **PG63966** — Gonçalo José Vieira de Castro
- **PG64019** — Pedro Miguel Cardoso Ribeiro

## Phase 1 ideas — Groups PL2-G5 and PL5-G6, 2026/2027

Automatic subtitles and frame extraction were adapted by the lecturers from these groups'
Phase 1 submissions (see [Video Tools](README.md#-video-tools)); they are not wholesale imports.

**PL2-G5** — automatic subtitles with local Faster-Whisper, speech/no-audio handling, and
interval-based frame sampling with bounded output:

- **PG63933** — Cláudio Rafael Oliveira Ferreira
- **PG63948** — Diogo Linhares Campos
- **PG64003** — Marco António Ferreira Abreu
- **PG64010** — Nelson Daniel Araújo Sousa

**PL5-G6** — count-based PNG/JPEG frame extraction, frame manifests with timestamps and atomic
output:

- **PG64011** — Nuno Daniel Abreu da Silva
- **PG64042** — Vicente Alexandre Fernandes da Silva
- **PG64044** — Vítor Hugo Inácio Mina
- **PG65418** — João Pedro Belece Bernardo

## Phase 3 — Production-ready feature integration (2026/2027)

Integrated three production-ready features (polymorphic advanced color grading with 3D `.cube`
LUTs, polymorphic local face anonymization with OpenCV YuNet, and video silence/pause removal),
resilient RabbitMQ image workers, shared polymorphic cores, automated tests, and deployment
hardening:

- **PG65406** — Diogo Henrique Costa Ferreira

### Phase 1 origin teams credited for Phase 3 features

The three Phase 3 features were adapted from the specifications and MVP implementations of the
following Phase 1 groups (2026/2027):

**PL3-G7** (`UC-VID-005`) — color grading presets, gamma adjustment, and 3D `.cube` LUT validation:

- **PG62405** — João Afonso Almeida Sousa
- **PG63951** — Duarte Pinto Bravo
- **PG63976** — Ivo Costa Sousa
- **PG64022** — Ricardo Eusebio Cerqueira
- **PG65445** — Tiago Gonçalves Melo

**PL1-G7** (`UC-VID-002`) — advanced color treatment specification, finite numeric guards, and non-destructive frame validation:

- **PG63945** — Diogo Filipe Oliveira da Silva
- **PG64179** — Rui Miguel Geraldes Branco da Cruz
- **PG65402** — David Filipe Rocha Figueiredo
- **PG65406** — Diogo Henrique Costa Ferreira
- **PG65419** — João Pedro Silva de Carvalho

**PL2-G5** (`UC-VID-004`, also credited above) — local OpenCV YuNet ONNX face detection, bounding-box padding, downscaled blur/pixelation, and N-frame detection stride.

**PL2-G6** (`UC-VID-001`) — audio-only streaming RMS silence detection, soft/balanced/aggressive profiles, speech margin preservation, and frame-aligned FFmpeg concat cuts:

- **PG63923** — António Sousa
- **PG63926** — Bruno Vale
- **PG63927** — Bruno Sousa
- **PG63947** — Diogo Macedo
- **PG65442** — Sérgio Vieira

_Note: minor improvements and adjustments have also been introduced by the course lecturers._
