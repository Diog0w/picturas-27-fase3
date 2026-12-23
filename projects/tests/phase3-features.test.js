const test = require('node:test');
const assert = require('node:assert/strict');
const {
  VIDEO_TOOLS,
  VIDEO_ONLY_TOOLS,
  imageTools,
  videoPipeline,
  unsupportedVideoTools,
  videoOps,
  validateCubeText,
  validateColorGrade,
  validateBlurFaces,
  validateSilenceRemoval,
  validatePipeline,
  insertPipelineTool,
} = require('../utils/video');

function makeIdentityCube(size = 17) {
  const lines = ['TITLE "Identity"', `LUT_3D_SIZE ${size}`, 'DOMAIN_MIN 0 0 0', 'DOMAIN_MAX 1 1 1'];
  const denom = size - 1;
  for (let b = 0; b < size; b++) {
    for (let g = 0; g < size; g++) {
      for (let r = 0; r < size; r++) {
        lines.push(`${(r / denom).toFixed(4)} ${(g / denom).toFixed(4)} ${(b / denom).toFixed(4)}`);
      }
    }
  }
  return lines.join('\n');
}

test('color_grade and blur_faces are polymorphic; silence_removal is video-only', () => {
  const project = {
    imgs: [
      { _id: 'v1', media_type: 'video' },
      { _id: 'v2', media_type: 'video' },
      { _id: 'i1', media_type: 'image' },
    ],
    tools: [
      { position: 0, procedure: 'color_grade', params: { preset: 'cinematic', intensity: 80, gamma: 1.0 } },
      { position: 1, procedure: 'silence_removal', params: { profile: 'balanced', thresholdDb: -35, minPauseSec: 0.7, marginMs: 150, backgroundMusic: false } },
      { position: 2, procedure: 'blur_faces', params: { mode: 'blur', strength: 6, padding: 20 } },
    ],
  };

  assert.ok(VIDEO_TOOLS.includes('color_grade'));
  assert.ok(VIDEO_TOOLS.includes('blur_faces'));
  assert.ok(VIDEO_TOOLS.includes('silence_removal'));
  assert.ok(VIDEO_ONLY_TOOLS.includes('silence_removal'));
  assert.ok(!VIDEO_ONLY_TOOLS.includes('color_grade'));
  assert.ok(!VIDEO_ONLY_TOOLS.includes('blur_faces'));

  assert.deepEqual(imageTools(project).map((t) => t.procedure), ['color_grade', 'blur_faces']);
  assert.deepEqual(videoPipeline(project, 'v1').map((t) => t.procedure), ['color_grade', 'silence_removal', 'blur_faces']);
  assert.deepEqual(videoPipeline(project, 'v2').map((t) => t.procedure), ['color_grade', 'silence_removal', 'blur_faces']);
  assert.deepEqual(unsupportedVideoTools(project), []);
  assert.equal(videoOps(project), 6);
  assert.equal(validatePipeline(project.tools), null);
});

test('new tools are automatically inserted before terminal extract_frames', () => {
  const extractor = { procedure: 'extract_frames', params: { mode: 'count', count: 4, interval: 1, format: 'png' } };
  let tools = insertPipelineTool([], extractor);
  tools = insertPipelineTool(tools, { procedure: 'silence_removal', params: { profile: 'balanced' } });
  tools = insertPipelineTool(tools, { procedure: 'color_grade', params: { preset: 'warm', intensity: 100, gamma: 1.0 } });
  tools = insertPipelineTool(tools, { procedure: 'blur_faces', params: { mode: 'pixelate', strength: 5, padding: 15 } });

  assert.deepEqual(
    tools.map((t) => [t.procedure, t.position]),
    [
      ['silence_removal', 0],
      ['color_grade', 1],
      ['blur_faces', 2],
      ['extract_frames', 3],
    ]
  );
  assert.equal(validatePipeline(tools), null);
});

test('color_grade validates presets, ranges, and 3D .cube LUT structure', () => {
  assert.equal(validateColorGrade({ preset: 'cinematic', intensity: 75, gamma: 1.2 }), null);
  assert.equal(validateColorGrade({ preset: 'none', intensity: 100, gamma: 1.0, lutContent: makeIdentityCube(17), lutName: 'id.cube' }), null);

  assert.match(validateColorGrade({ preset: 'neon' }), /Unknown color grade preset/);
  assert.match(validateColorGrade({ preset: 'sepia', intensity: 150 }), /intensity/);
  assert.match(validateColorGrade({ preset: 'sepia', intensity: -1 }), /intensity/);
  assert.match(validateColorGrade({ preset: 'sepia', gamma: 0.1 }), /gamma/);
  assert.match(validateColorGrade({ preset: 'sepia', gamma: 4.0 }), /gamma/);

  assert.match(validateCubeText('LUT_1D_SIZE 17\n0 0 0'), /1D LUT/);
  assert.match(validateCubeText('LUT_3D_SIZE 9\n0 0 0'), /Unsupported 3D LUT grid size/);
  assert.match(validateCubeText('0 0 0\n1 1 1'), /Missing LUT_3D_SIZE/);
  assert.match(validateCubeText('LUT_3D_SIZE 17\nDOMAIN_MIN 0.1 0 0\n0 0 0'), /DOMAIN_MIN/);
  assert.match(validateCubeText('LUT_3D_SIZE 17\n1.5 0 0'), /\[0\.0, 1\.0\]/);
  assert.match(validateCubeText('LUT_3D_SIZE 17\n0 0 0\n'), /Expected 4913 RGB entries/);
});

test('blur_faces validates mode, strength, and padding bounds', () => {
  assert.equal(validateBlurFaces({ mode: 'blur', strength: 1, padding: 0 }), null);
  assert.equal(validateBlurFaces({ mode: 'pixelate', strength: 10, padding: 100 }), null);

  assert.match(validateBlurFaces({ mode: 'mosaic', strength: 5, padding: 20 }), /blur.*pixelate/);
  assert.match(validateBlurFaces({ mode: 'blur', strength: 0, padding: 20 }), /strength/);
  assert.match(validateBlurFaces({ mode: 'blur', strength: 11, padding: 20 }), /strength/);
  assert.match(validateBlurFaces({ mode: 'blur', strength: 5, padding: -5 }), /padding/);
  assert.match(validateBlurFaces({ mode: 'blur', strength: 5, padding: 101 }), /padding/);
});

test('silence_removal validates uniqueness, scope, and numeric limits', () => {
  const valid = {
    procedure: 'silence_removal',
    params: { profile: 'balanced', thresholdDb: -35, minPauseSec: 0.7, marginMs: 150, backgroundMusic: true },
  };
  assert.equal(validateSilenceRemoval([valid]), null);
  assert.match(validateSilenceRemoval([valid, valid]), /Only one silence removal/);
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { imgId: 'v1', profile: 'balanced' } }]),
    /all videos/
  );
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { profile: 'extreme' } }]),
    /profile/
  );
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { thresholdDb: -10 } }]),
    /threshold/
  );
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { minPauseSec: 0.1 } }]),
    /pause/
  );
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { marginMs: 1500 } }]),
    /margin/
  );
  assert.match(
    validateSilenceRemoval([{ procedure: 'silence_removal', params: { backgroundMusic: 'yes' } }]),
    /boolean/
  );
});
