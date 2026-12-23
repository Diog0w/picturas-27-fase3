import { useEffect, useState } from "react";
import { VolumeX } from "lucide-react";
import { ToolbarButton } from "./toolbar-button";
import { Input } from "../ui/input";
import { Label } from "../ui/label";
import { useCurrentImage, useProjectInfo, useUnsavedChanges } from "@/providers/project-provider";
import { isVideo } from "@/lib/projects";
import { SilenceProfile, SilenceRemovalToolParams } from "@/lib/tool-types";

const PROFILE_PRESETS: Record<Exclude<SilenceProfile, "custom">, Omit<SilenceRemovalToolParams, "profile" | "backgroundMusic">> = {
  soft: { thresholdDb: -40, minPauseSec: 1.0, marginMs: 250 },
  balanced: { thresholdDb: -35, minPauseSec: 0.7, marginMs: 150 },
  aggressive: { thresholdDb: -30, minPauseSec: 0.4, marginMs: 80 },
};

const defaults: SilenceRemovalToolParams = {
  profile: "balanced",
  ...PROFILE_PRESETS.balanced,
  backgroundMusic: false,
};

export default function SilenceRemovalTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [params, setParams] = useState<SilenceRemovalToolParams>(defaults);
  const project = useProjectInfo();
  const selected = useCurrentImage();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  useEffect(() => {
    const saved = project.tools.find((t) => t.procedure === "silence_removal");
    setParams(saved ? { ...defaults, ...(saved.params as SilenceRemovalToolParams) } : defaults);
  }, [open, project.tools]);

  const update = (changes: Partial<SilenceRemovalToolParams>) => {
    setParams((prev) => ({ ...prev, ...changes }));
    setHasUnsavedChanges(true);
  };

  const handleProfileChange = (profile: SilenceProfile) => {
    if (profile === "custom") {
      update({ profile });
    } else {
      update({ profile, ...PROFILE_PRESETS[profile] });
    }
  };

  const valid =
    Number.isFinite(params.thresholdDb) &&
    params.thresholdDb >= -60 &&
    params.thresholdDb <= -20 &&
    Number.isFinite(params.minPauseSec) &&
    params.minPauseSec >= 0.3 &&
    params.minPauseSec <= 5.0 &&
    Number.isFinite(params.marginMs) &&
    params.marginMs >= 0 &&
    params.marginMs <= 1000;

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      icon={VolumeX}
      label="Remove Silences"
      disabled={disabled}
      saveDisabled={!valid}
      previewDisabled={!valid || !isVideo(selected ?? undefined)}
      tool={{ procedure: "silence_removal", params }}
      onDefault={() => {
        setParams(defaults);
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-3 max-w-72">
        <p className="text-xs text-muted-foreground">
          Detects and cuts silent pauses from every video in the project while
          keeping audio and video synchronized. Images and videos without audio
          are left unchanged.
        </p>

        <div className="space-y-1">
          <Label htmlFor="sil-profile">Profile</Label>
          <select
            id="sil-profile"
            className="w-full rounded border bg-background p-2 text-sm"
            value={params.profile}
            onChange={(e) => handleProfileChange(e.target.value as SilenceProfile)}
          >
            <option value="soft">Soft (-40 dB, 1.0 s, 250 ms)</option>
            <option value="balanced">Balanced (-35 dB, 0.7 s, 150 ms)</option>
            <option value="aggressive">Aggressive (-30 dB, 0.4 s, 80 ms)</option>
            <option value="custom">Custom</option>
          </select>
        </div>

        <div className="space-y-1">
          <Label htmlFor="sil-threshold">Silence threshold (-60 to -20 dB)</Label>
          <Input
            id="sil-threshold"
            type="number"
            min={-60}
            max={-20}
            step={1}
            value={Number.isNaN(params.thresholdDb) ? "" : params.thresholdDb}
            onChange={(e) => update({ profile: "custom", thresholdDb: e.target.valueAsNumber })}
          />
        </div>

        <div className="space-y-1">
          <Label htmlFor="sil-min-pause">Minimum pause (0.3–5.0 s)</Label>
          <Input
            id="sil-min-pause"
            type="number"
            min={0.3}
            max={5.0}
            step={0.1}
            value={Number.isNaN(params.minPauseSec) ? "" : params.minPauseSec}
            onChange={(e) => update({ profile: "custom", minPauseSec: e.target.valueAsNumber })}
          />
        </div>

        <div className="space-y-1">
          <Label htmlFor="sil-margin">Speech margin (0–1000 ms)</Label>
          <Input
            id="sil-margin"
            type="number"
            min={0}
            max={1000}
            step={10}
            value={Number.isNaN(params.marginMs) ? "" : params.marginMs}
            onChange={(e) => update({ profile: "custom", marginMs: e.target.valueAsNumber })}
          />
        </div>

        <label className="flex items-center gap-2 text-xs cursor-pointer">
          <input
            type="checkbox"
            checked={params.backgroundMusic}
            onChange={(e) => update({ backgroundMusic: e.target.checked })}
          />
          <span>Video has background music (voice-band filter)</span>
        </label>

        {!valid && (
          <p role="alert" className="text-xs text-destructive">
            Check threshold (-60 to -20 dB), pause (0.3–5 s), and margin (0–1000 ms).
          </p>
        )}

        <p className="text-xs text-muted-foreground">
          Place before automatic subtitles for faster and synchronized captions.
        </p>
      </div>
    </ToolbarButton>
  );
}
