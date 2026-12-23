// Video and Phase 3 pipeline support in the projects orchestrator.
// Media type detection, reading characteristics with ffprobe, profile limits,
// and validation of pipeline rules and tool parameters (defense in depth).
const { execFile } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { v4: uuidv4 } = require("uuid");

// Accepted input containers and codecs
const VIDEO_EXTENSIONS = [".mp4", ".mov", ".webm"];
const VIDEO_MIMES = ["video/mp4", "video/quicktime", "video/webm"];
const ALLOWED_VIDEO_CODECS = ["h264", "hevc", "vp8", "vp9", "av1", "mpeg4"];

// Effects the video worker can apply
const VIDEO_TOOLS = [
  "brightness", "contrast", "saturation", "rotate", "resize",
  "binarization", "cut", "border", "color_grade", "blur_faces",
  "trim", "speed", "subtitles", "silence_removal", "extract_frames",
];
// Effects that only exist for video (images ignore them)
const VIDEO_ONLY_TOOLS = ["trim", "speed", "subtitles", "silence_removal", "extract_frames"];

// Effects that belong to the video they were defined on (params.imgId),
// because their values only make sense for that video
const PER_VIDEO_TOOLS = ["trim", "speed"];

// Color grading constants (mirrored in Tools/utils/color_grade_core.py)
const COLOR_GRADE_PRESETS = [
  "none", "cinematic", "warm", "cool", "vintage", "sepia", "bw", "high_contrast",
];
const ALLOWED_LUT_SIZES = [17, 33, 65];
const MAX_LUT_BYTES = parseInt(process.env.COLOR_GRADE_MAX_LUT_BYTES || "1572864", 10);

// Face anonymization constants (mirrored in Tools/utils/blur_faces_core.py)
const BLUR_FACES_MODES = ["blur", "pixelate"];

// Silence removal constants (mirrored in Tools/video/silence_removal.py)
const SILENCE_PROFILES = ["soft", "balanced", "aggressive", "custom"];

const num = (name, def) => {
  const v = parseFloat(process.env[name]);
  return Number.isFinite(v) ? v : def;
};

// Per-profile limits, configurable through environment variables.
// Anonymous users cannot edit video.
const VIDEO_LIMITS = {
  anonymous: null,
  free: {
    maxDurationS: num("VIDEO_FREE_MAX_DURATION_S", 60),
    maxSizeMB: num("VIDEO_FREE_MAX_SIZE_MB", 100),
    maxWidth: 1920,
    maxHeight: 1080,
  },
  premium: {
    maxDurationS: num("VIDEO_PREMIUM_MAX_DURATION_S", 600),
    maxSizeMB: num("VIDEO_PREMIUM_MAX_SIZE_MB", 1024),
    maxWidth: 3840,
    maxHeight: 2160,
  },
};

function isVideoFile(originalname, mimetype) {
  const ext = path.extname(originalname || "").toLowerCase();
  return VIDEO_EXTENSIONS.includes(ext) || (mimetype || "").startsWith("video/");
}

function isVideoMedia(img) {
  return img && img.media_type === "video";
}

// Result name: edited video is always MP4
function videoOutputName(originalname) {
  const base = path.basename(originalname, path.extname(originalname));
  return `${base}.mp4`;
}

function ffprobe(filePath) {
  return new Promise((resolve, reject) => {
    execFile(
      "ffprobe",
      ["-v", "error", "-print_format", "json", "-show_format", "-show_streams", filePath],
      { maxBuffer: 10 * 1024 * 1024 },
      (err, stdout) => {
        if (err) return reject(new Error("Unreadable or corrupted video file"));
        try {
          resolve(JSON.parse(stdout));
        } catch (e) {
          reject(new Error("Unreadable or corrupted video file"));
        }
      }
    );
  });
}

// Reads the characteristics of an in-memory video
async function probeVideoBuffer(buffer, originalname) {
  const tmp = path.join(os.tmpdir(), `${uuidv4()}${path.extname(originalname || ".mp4")}`);
  fs.writeFileSync(tmp, buffer);
  try {
    const data = await ffprobe(tmp);
    const streams = data.streams || [];
    const video = streams.find((s) => s.codec_type === "video");
    const audio = streams.find((s) => s.codec_type === "audio");
    if (!video) throw new Error("The file has no video stream");

    const duration = parseFloat((data.format || {}).duration || video.duration || "0");
    const [n, d] = String(video.avg_frame_rate || video.r_frame_rate || "0/1").split("/");
    const fps = parseFloat(d) ? parseFloat(n) / parseFloat(d) : 0;

    return {
      duration,
      width: video.width,
      height: video.height,
      fps: Math.round(fps * 100) / 100,
      video_codec: video.codec_name,
      audio_codec: audio ? audio.codec_name : null,
      format_name: (data.format || {}).format_name,
      size_bytes: buffer.length,
    };
  } finally {
    fs.rmSync(tmp, { force: true });
  }
}

// Validates a video against the accepted formats and the profile limits.
// Returns null if accepted, or a message with the rejection reason.
function validateVideo(meta, originalname, mimetype, userType) {
  const ext = path.extname(originalname || "").toLowerCase();
  if (!VIDEO_EXTENSIONS.includes(ext) && !VIDEO_MIMES.includes(mimetype)) {
    return `Unsupported video format. Accepted formats: ${VIDEO_EXTENSIONS.join(", ")}`;
  }
  if (!ALLOWED_VIDEO_CODECS.includes(meta.video_codec)) {
    return `Unsupported video codec '${meta.video_codec}'. Accepted codecs: ${ALLOWED_VIDEO_CODECS.join(", ")}`;
  }
  if (!(meta.duration > 0)) {
    return "Could not determine the video duration";
  }

  const limits = VIDEO_LIMITS[userType];
  if (!limits) {
    return "Anonymous users cannot upload videos. Create an account to edit video.";
  }
  if (meta.duration > limits.maxDurationS) {
    return `The video is ${meta.duration.toFixed(1)} s long and your profile limit is ${limits.maxDurationS} s`;
  }
  if (meta.size_bytes > limits.maxSizeMB * 1024 * 1024) {
    return `The video is ${(meta.size_bytes / 1048576).toFixed(1)} MB and your profile limit is ${limits.maxSizeMB} MB`;
  }
  const longSide = Math.max(meta.width, meta.height);
  const shortSide = Math.min(meta.width, meta.height);
  if (longSide > limits.maxWidth || shortSide > limits.maxHeight) {
    return `Resolution ${meta.width}x${meta.height} exceeds your profile limit (${limits.maxWidth}x${limits.maxHeight})`;
  }
  return null;
}

// Pipeline tools that apply to images (video-only tools are skipped)
function imageTools(project) {
  return [...(project.tools || [])]
    .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
    .filter((t) => !VIDEO_ONLY_TOOLS.includes(t.procedure));
}

// Trim and speed belong to the video they were defined on.
// Every other effect applies to all media of the project.
function appliesToVideo(tool, imgId) {
  if (!PER_VIDEO_TOOLS.includes(tool.procedure)) return true;
  const target = tool.params && tool.params.imgId;
  return !target || String(target) === String(imgId);
}

// The ordered pipeline of one video, sent to the video worker in a single message
function videoPipeline(project, imgId) {
  return [...(project.tools || [])]
    .sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
    .filter((t) => appliesToVideo(t, imgId))
    .map((t) => ({ procedure: t.procedure, params: t.params }));
}

// Pipeline effects that make no sense for video
function unsupportedVideoTools(project) {
  return (project.tools || [])
    .map((t) => t.procedure)
    .filter((p) => !VIDEO_TOOLS.includes(p));
}

function isFiniteNumber(val) {
  return typeof val === "number" && Number.isFinite(val);
}

// Validates a 3D .cube LUT text payload (aligned with Tools/utils/color_grade_core.py)
function validateCubeText(text) {
  if (typeof text !== "string") return "LUT content must be a UTF-8 string";
  if (Buffer.byteLength(text, "utf8") > MAX_LUT_BYTES) {
    return `LUT file exceeds maximum allowed size (${Math.floor(MAX_LUT_BYTES / 1024)} KB)`;
  }

  let size = null;
  let entries = 0;
  const lines = text.split(/\r?\n/);

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line || line.startsWith("#")) continue;

    const parts = line.split(/\s+/);
    const head = parts[0].toUpperCase();

    if (head === "TITLE") continue;
    if (head === "LUT_1D_SIZE") return "1D LUT files are not supported; provide a 3D .cube LUT";
    if (head === "LUT_3D_SIZE") {
      if (size !== null) return `Line ${i + 1}: duplicate LUT_3D_SIZE header`;
      if (parts.length !== 2 || !/^\d+$/.test(parts[1])) return `Line ${i + 1}: invalid LUT_3D_SIZE header`;
      size = parseInt(parts[1], 10);
      if (!ALLOWED_LUT_SIZES.includes(size)) {
        return `Unsupported 3D LUT grid size ${size} (supported: 17, 33, 65)`;
      }
      continue;
    }
    if (head === "DOMAIN_MIN" || head === "DOMAIN_MAX") {
      const expected = head === "DOMAIN_MIN" ? [0, 0, 0] : [1, 1, 1];
      if (parts.length !== 4) return `Line ${i + 1}: invalid ${head} header`;
      const nums = parts.slice(1).map(Number);
      if (nums.some((n) => !Number.isFinite(n)) || nums.some((n, idx) => n !== expected[idx])) {
        return `Line ${i + 1}: only default ${head} ${expected.join(" ")} is supported`;
      }
      continue;
    }

    if (size === null) return "Missing LUT_3D_SIZE header before LUT data";
    if (parts.length !== 3) return `Line ${i + 1}: expected 3 RGB values`;
    const nums = parts.map(Number);
    if (nums.some((n) => !Number.isFinite(n) || n < 0 || n > 1)) {
      return `Line ${i + 1}: LUT values must be finite numbers in [0.0, 1.0]`;
    }
    entries += 1;
  }

  if (size === null) return "Missing LUT_3D_SIZE header";
  const expectedEntries = size * size * size;
  if (entries !== expectedEntries) {
    return `Expected ${expectedEntries} RGB entries for ${size}^3 LUT, found ${entries}`;
  }
  return null;
}

function validateColorGrade(params) {
  if (!params || typeof params !== "object" || Array.isArray(params)) {
    return "Color grade parameters are required";
  }
  const preset = params.preset ?? "none";
  if (typeof preset !== "string" || !COLOR_GRADE_PRESETS.includes(preset)) {
    return `Unknown color grade preset '${preset}'`;
  }
  const intensity = params.intensity ?? 100;
  if (!isFiniteNumber(intensity) || intensity < 0 || intensity > 100) {
    return "Color grade intensity must be a number between 0 and 100";
  }
  const gamma = params.gamma ?? 1;
  if (!isFiniteNumber(gamma) || gamma < 0.2 || gamma > 3) {
    return "Color grade gamma must be a number between 0.2 and 3";
  }
  if (params.lutContent !== undefined && params.lutContent !== null && params.lutContent !== "") {
    const lutError = validateCubeText(params.lutContent);
    if (lutError) return lutError;
  }
  if (params.lutName !== undefined && params.lutName !== null && typeof params.lutName !== "string") {
    return "Color grade lutName must be a string";
  }
  return null;
}

function validateBlurFaces(params) {
  if (!params || typeof params !== "object" || Array.isArray(params)) {
    return "Face anonymization parameters are required";
  }
  const mode = params.mode ?? "blur";
  if (!BLUR_FACES_MODES.includes(mode)) {
    return "Face anonymization mode must be 'blur' or 'pixelate'";
  }
  const strength = params.strength ?? 5;
  if (!isFiniteNumber(strength) || strength < 1 || strength > 10) {
    return "Face anonymization strength must be a number between 1 and 10";
  }
  const padding = params.padding ?? 20;
  if (!isFiniteNumber(padding) || padding < 0 || padding > 100) {
    return "Face anonymization padding must be a number between 0 and 100";
  }
  return null;
}

function validateSilenceRemoval(tools) {
  const silences = (tools || []).filter((tool) => tool.procedure === "silence_removal");
  if (silences.length === 0) return null;
  if (silences.length > 1) return "Only one silence removal tool is allowed per pipeline";
  const params = silences[0].params;
  if (!params || typeof params !== "object" || Array.isArray(params)) {
    return "Silence removal parameters are required";
  }
  if (params.imgId !== undefined) {
    return "Silence removal applies to all videos, not a single video";
  }
  const profile = String(params.profile ?? "balanced").toLowerCase();
  if (!SILENCE_PROFILES.includes(profile)) {
    return "Silence removal profile must be soft, balanced, aggressive, or custom";
  }
  if (params.thresholdDb !== undefined && (!isFiniteNumber(params.thresholdDb) || params.thresholdDb < -60 || params.thresholdDb > -20)) {
    return "Silence threshold must be between -60 and -20 dB";
  }
  if (params.minPauseSec !== undefined && (!isFiniteNumber(params.minPauseSec) || params.minPauseSec < 0.3 || params.minPauseSec > 5)) {
    return "Minimum pause duration must be between 0.3 and 5 seconds";
  }
  if (params.marginMs !== undefined && (!isFiniteNumber(params.marginMs) || params.marginMs < 0 || params.marginMs > 1000)) {
    return "Speech margin must be between 0 and 1000 ms";
  }
  if (params.backgroundMusic !== undefined && typeof params.backgroundMusic !== "boolean") {
    return "backgroundMusic must be a boolean";
  }
  return null;
}

// Extraction changes the output from video to images, so it must be terminal.
function validateFrameExtraction(tools) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const extractors = ordered.filter((tool) => tool.procedure === "extract_frames");
  if (extractors.length === 0) return null;
  if (extractors.length !== 1) return "Only one frame extraction tool is allowed";
  const tool = extractors[0];
  if (ordered[ordered.length - 1] !== tool) return "Frame extraction must be the last tool in the pipeline";
  const params = tool.params;
  if (!params || typeof params !== "object" || Array.isArray(params)) return "Frame extraction parameters are required";
  if (params.imgId !== undefined) return "Frame extraction applies to all videos, not a single video";
  if (!["count", "interval"].includes(params.mode)) return "Frame extraction mode must be count or interval";
  if (!["png", "jpeg"].includes(params.format)) return "Frame extraction format must be png or jpeg";
  if (params.mode === "count" && (!Number.isInteger(params.count) || params.count < 1 || params.count > 100)) {
    return "Frame count must be an integer between 1 and 100";
  }
  if (params.mode === "interval" && (typeof params.interval !== "number" || !Number.isFinite(params.interval) || params.interval <= 0)) {
    return "Frame interval must be a positive number of seconds";
  }
  return null;
}

// Validates all pipeline ordering constraints and Phase 3 tool parameters.
function validatePipeline(tools) {
  const extractionErr = validateFrameExtraction(tools);
  if (extractionErr) return extractionErr;

  const silenceErr = validateSilenceRemoval(tools);
  if (silenceErr) return silenceErr;

  for (const tool of tools || []) {
    if (tool.procedure === "color_grade") {
      const err = validateColorGrade(tool.params);
      if (err) return err;
    } else if (tool.procedure === "blur_faces") {
      const err = validateBlurFaces(tool.params);
      if (err) return err;
    }
  }
  return null;
}

// Newly added effects run before the terminal extractor, regardless of client position.
function insertPipelineTool(tools, tool) {
  const ordered = [...(tools || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const terminal = ordered.findIndex((item) => item.procedure === "extract_frames");
  ordered.splice(terminal < 0 || tool.procedure === "extract_frames" ? ordered.length : terminal, 0, tool);
  return ordered.map((item, position) => ({ ...(item.toObject ? item.toObject() : item), position }));
}

// One operation per applied effect, per video, regardless of duration
function videoOps(project) {
  return (project.imgs || [])
    .filter(isVideoMedia)
    .reduce((acc, img) => acc + videoPipeline(project, img._id).length, 0);
}

module.exports = {
  VIDEO_LIMITS,
  VIDEO_TOOLS,
  VIDEO_ONLY_TOOLS,
  COLOR_GRADE_PRESETS,
  BLUR_FACES_MODES,
  SILENCE_PROFILES,
  isVideoFile,
  isVideoMedia,
  videoOutputName,
  probeVideoBuffer,
  validateVideo,
  imageTools,
  videoPipeline,
  unsupportedVideoTools,
  videoOps,
  validateCubeText,
  validateColorGrade,
  validateBlurFaces,
  validateSilenceRemoval,
  validateFrameExtraction,
  validatePipeline,
  insertPipelineTool,
};
