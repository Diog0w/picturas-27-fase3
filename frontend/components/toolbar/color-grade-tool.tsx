import { useEffect, useState } from "react";
import { Palette } from "lucide-react";
import { ToolbarButton } from "./toolbar-button";
import { Input } from "../ui/input";
import { Label } from "../ui/label";
import { Button } from "../ui/button";
import { useProjectInfo, useUnsavedChanges } from "@/providers/project-provider";
import { useSession } from "@/providers/session-provider";
import { ColorGradePreset, ColorGradeToolParams } from "@/lib/tool-types";

const MAX_LUT_BYTES = 1_572_864; // 1.5 MB

const defaults: ColorGradeToolParams = {
  preset: "cinematic",
  intensity: 100,
  gamma: 1.0,
};

const PRESET_OPTIONS: { value: ColorGradePreset; label: string }[] = [
  { value: "none", label: "None (gamma / LUT only)" },
  { value: "cinematic", label: "Cinematic (teal & amber)" },
  { value: "warm", label: "Warm golden" },
  { value: "cool", label: "Cool cyan" },
  { value: "vintage", label: "Vintage film" },
  { value: "sepia", label: "Sepia" },
  { value: "bw", label: "Black & White" },
  { value: "high_contrast", label: "High contrast" },
];

export default function ColorGradeTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [params, setParams] = useState<ColorGradeToolParams>(defaults);
  const [lutError, setLutError] = useState<string | null>(null);
  const project = useProjectInfo();
  const session = useSession();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  const isPremiumUser = session.user.type === "premium";

  useEffect(() => {
    const saved = project.tools.find((t) => t.procedure === "color_grade");
    if (saved) {
      setParams({ ...defaults, ...(saved.params as ColorGradeToolParams) });
    } else {
      setParams(defaults);
    }
    setLutError(null);
  }, [open, project.tools]);

  const update = (changes: Partial<ColorGradeToolParams>) => {
    setParams((prev) => ({ ...prev, ...changes }));
    setHasUnsavedChanges(true);
  };

  async function handleLutFile(file: File | null) {
    setLutError(null);
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".cube")) {
      setLutError("Select a .cube 3D LUT file.");
      return;
    }
    if (file.size > MAX_LUT_BYTES) {
      setLutError("LUT file exceeds the 1.5 MB limit.");
      return;
    }
    const text = await file.text();
    if (!/LUT_3D_SIZE/i.test(text)) {
      setLutError("Invalid .cube file: missing LUT_3D_SIZE header.");
      return;
    }
    update({ lutContent: text, lutName: file.name });
  }

  const hasEffect =
    params.preset !== "none" ||
    Boolean(params.lutContent) ||
    Math.abs(params.gamma - 1.0) > 1e-6;
  const valid =
    !lutError &&
    Number.isFinite(params.intensity) &&
    params.intensity >= 0 &&
    params.intensity <= 100 &&
    Number.isFinite(params.gamma) &&
    params.gamma >= 0.2 &&
    params.gamma <= 3.0 &&
    hasEffect &&
    (!params.lutContent || isPremiumUser);

  const payload: ColorGradeToolParams = {
    preset: params.preset,
    intensity: params.intensity,
    gamma: params.gamma,
    ...(params.lutContent ? { lutContent: params.lutContent, lutName: params.lutName } : {}),
  };

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      icon={Palette}
      label="Color Grading / LUT"
      disabled={disabled}
      saveDisabled={!valid}
      previewDisabled={!valid}
      tool={{ procedure: "color_grade", params: payload }}
      onDefault={() => {
        setParams(defaults);
        setLutError(null);
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-3 max-w-72">
        <p className="text-xs text-muted-foreground">
          Applies cinema presets, gamma adjustment, or custom 3D .cube LUTs to
          both images and videos in the project.
        </p>

        <div className="space-y-1">
          <Label htmlFor="cg-preset">Preset</Label>
          <select
            id="cg-preset"
            className="w-full rounded border bg-background p-2 text-sm"
            value={params.preset}
            onChange={(e) => update({ preset: e.target.value as ColorGradePreset })}
          >
            {PRESET_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="space-y-1">
          <Label htmlFor="cg-intensity">Intensity ({Math.round(params.intensity)}%)</Label>
          <Input
            id="cg-intensity"
            type="number"
            min={0}
            max={100}
            step={5}
            value={Number.isNaN(params.intensity) ? "" : params.intensity}
            onChange={(e) => update({ intensity: e.target.valueAsNumber })}
          />
        </div>

        <div className="space-y-1">
          <Label htmlFor="cg-gamma">Gamma (0.2–3.0)</Label>
          <Input
            id="cg-gamma"
            type="number"
            min={0.2}
            max={3.0}
            step={0.1}
            value={Number.isNaN(params.gamma) ? "" : params.gamma}
            onChange={(e) => update({ gamma: e.target.valueAsNumber })}
          />
        </div>

        <div className="space-y-1">
          <Label htmlFor="cg-lut">Custom 3D LUT (.cube, Premium)</Label>
          <Input
            id="cg-lut"
            type="file"
            accept=".cube"
            disabled={!isPremiumUser}
            onChange={(e) => handleLutFile(e.target.files?.[0] ?? null)}
          />
          {!isPremiumUser && (
            <p className="text-[11px] text-muted-foreground">
              Upgrade to Premium to import custom 3D .cube LUT files.
            </p>
          )}
          {params.lutContent && (
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span className="truncate">{params.lutName || "Custom .cube LUT"}</span>
              <Button
                type="button"
                variant="ghost"
                className="h-6 px-2 text-xs"
                onClick={() => update({ lutContent: undefined, lutName: undefined })}
              >
                Remove
              </Button>
            </div>
          )}
        </div>

        {lutError && (
          <p role="alert" className="text-xs text-destructive">
            {lutError}
          </p>
        )}
        {!lutError && !valid && (
          <p role="alert" className="text-xs text-destructive">
            Choose a preset, gamma change, or valid 3D LUT with valid ranges.
          </p>
        )}
      </div>
    </ToolbarButton>
  );
}
