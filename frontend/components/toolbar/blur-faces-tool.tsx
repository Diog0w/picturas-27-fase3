import { useEffect, useState } from "react";
import { EyeOff } from "lucide-react";
import { ToolbarButton } from "./toolbar-button";
import { Input } from "../ui/input";
import { Label } from "../ui/label";
import { useProjectInfo, useUnsavedChanges } from "@/providers/project-provider";
import { BlurFacesToolParams } from "@/lib/tool-types";

const defaults: BlurFacesToolParams = {
  mode: "blur",
  strength: 5,
  padding: 20,
};

export default function BlurFacesTool({ disabled }: { disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [params, setParams] = useState<BlurFacesToolParams>(defaults);
  const project = useProjectInfo();
  const { setHasUnsavedChanges } = useUnsavedChanges();

  useEffect(() => {
    const saved = project.tools.find((t) => t.procedure === "blur_faces");
    setParams(saved ? { ...defaults, ...(saved.params as BlurFacesToolParams) } : defaults);
  }, [open, project.tools]);

  const update = (changes: Partial<BlurFacesToolParams>) => {
    setParams((prev) => ({ ...prev, ...changes }));
    setHasUnsavedChanges(true);
  };

  const valid =
    (params.mode === "blur" || params.mode === "pixelate") &&
    Number.isFinite(params.strength) &&
    params.strength >= 1 &&
    params.strength <= 10 &&
    Number.isFinite(params.padding) &&
    params.padding >= 0 &&
    params.padding <= 100;

  return (
    <ToolbarButton
      open={open}
      setOpen={setOpen}
      icon={EyeOff}
      label="Anonymize Faces"
      isPremium={true}
      disabled={disabled}
      saveDisabled={!valid}
      previewDisabled={!valid}
      tool={{ procedure: "blur_faces", params }}
      onDefault={() => {
        setParams(defaults);
        setHasUnsavedChanges(false);
      }}
    >
      <div className="space-y-3 max-w-72">
        <p className="text-xs text-muted-foreground">
          Detects and anonymizes faces locally on both images and videos. Media
          without detected faces is kept unchanged.
        </p>

        <div className="space-y-1">
          <Label htmlFor="bf-mode">Method</Label>
          <select
            id="bf-mode"
            className="w-full rounded border bg-background p-2 text-sm"
            value={params.mode}
            onChange={(e) => update({ mode: e.target.value as BlurFacesToolParams["mode"] })}
          >
            <option value="blur">Gaussian blur</option>
            <option value="pixelate">Pixelate (mosaic)</option>
          </select>
        </div>

        <div className="space-y-1">
          <Label htmlFor="bf-strength">Strength (1–10)</Label>
          <Input
            id="bf-strength"
            type="number"
            min={1}
            max={10}
            step={1}
            value={Number.isNaN(params.strength) ? "" : params.strength}
            onChange={(e) => update({ strength: e.target.valueAsNumber })}
          />
        </div>

        <div className="space-y-1">
          <Label htmlFor="bf-padding">Margin around face (0–100%)</Label>
          <Input
            id="bf-padding"
            type="number"
            min={0}
            max={100}
            step={5}
            value={Number.isNaN(params.padding) ? "" : params.padding}
            onChange={(e) => update({ padding: e.target.valueAsNumber })}
          />
        </div>

        {!valid && (
          <p role="alert" className="text-xs text-destructive">
            Strength must be 1–10 and margin must be 0–100%.
          </p>
        )}
      </div>
    </ToolbarButton>
  );
}
