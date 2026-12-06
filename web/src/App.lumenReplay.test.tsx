import { useEffect } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import fixture from "./__fixtures__/phase4-secondary-source.json";
import type { NVImage } from "@niivue/niivue";
import type { LumenReplayCArmOverlay } from "./lumenReplay";
import App from "./App";

const source = fixture.metadata;
const state = {
  case_id: source.case_id,
  title: "Synthetic Lumen replay app tracer",
  image_sha256: source.image_sha256,
  artifact_version: "1",
  spatial_units: "mm" as const,
  dimensions: source.dimensions,
  spacing_mm: source.spacing_mm,
  source_url: null,
  notes: "",
  measurements: [],
};
const native = {} as NVImage;

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  restoreOrCreateCase: vi.fn(async () => state),
}));
vi.mock("./nativeCaseSource", () => ({
  findNativeCaseSource: vi.fn(async () => source),
}));
vi.mock("./Viewer", () => ({
  default: ({
    file,
    onLoaded,
    onNativeVolume,
  }: {
    file: File;
    onLoaded: (info: unknown) => void;
    onNativeVolume: (v: unknown) => void;
  }) => {
    useEffect(() => {
      onNativeVolume({ file, image: native });
      onLoaded({
        dimensions: source.dimensions,
        spacing_mm: source.spacing_mm,
        spatial_units: "mm",
      });
    }, [file]);
    return <div>Native viewer ready</div>;
  },
}));
vi.mock("./ReformatStudio", () => ({ default: () => <div /> }));
vi.mock("./ProjectionOverlayStudio", () => ({ default: () => <div /> }));
vi.mock("./AbdominalOverlayPanel", () => ({ default: () => <div /> }));
vi.mock("./CoronaryCorrespondencePanel", () => ({ default: () => <div /> }));
vi.mock("./LumenAccessPanel", () => ({ default: () => <div /> }));
vi.mock("./LumenInteractivePanel", () => ({ default: () => <div /> }));
vi.mock("./LumenReplayPanel", () => ({
  default: ({
    onOverlayCArm,
  }: {
    onOverlayCArm?: (overlay: LumenReplayCArmOverlay | null) => void;
  }) => (
    <section aria-label="Lumen replay mock">
      <button
        type="button"
        onClick={() =>
          onOverlayCArm?.({
            identityKey: "mock-key",
            step: 14,
            wire: [
              [0, 0, 4],
              [0, 0, 12],
            ],
            wallN: 0.312,
            offRoute: false,
          })
        }
      >
        Overlay replay wire
      </button>
      <button type="button" onClick={() => onOverlayCArm?.(null)}>
        Clear replay wire
      </button>
    </section>
  ),
}));
vi.mock("./CArmStudio", () => ({
  default: ({
    lumenReplayOverlay,
  }: {
    lumenReplayOverlay?: LumenReplayCArmOverlay | null;
  }) => (
    <section aria-label="C-arm replay mock">
      <span>
        {lumenReplayOverlay
          ? `Wire overlay step ${lumenReplayOverlay.step} (${lumenReplayOverlay.wallN.toFixed(3)} N)`
          : "No wire overlay"}
      </span>
    </section>
  ),
}));

afterEach(() => {
  cleanup();
  localStorage.clear();
});

test("App wires LumenReplayPanel wire overlay into CArmStudio and exposes nav link", async () => {
  render(<App />);
  const bytes = Uint8Array.from(atob(fixture.nifti_base64), (c) =>
    c.charCodeAt(0),
  ).buffer;
  const file = new File([bytes], "synthetic-cta.nii.gz");
  Object.defineProperty(file, "arrayBuffer", { value: async () => bytes });
  fireEvent.change(screen.getByLabelText("Open CTA volume"), {
    target: { files: [file] },
  });

  await screen.findByText("Native viewer ready");
  const navLink = await screen.findByRole("link", { name: "Nav replay" });
  expect(navLink.getAttribute("href")).toBe("#lumen-nav-replay");
  expect(screen.getByText("No wire overlay")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Overlay replay wire" }));
  expect(screen.getByText("Wire overlay step 14 (0.312 N)")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Clear replay wire" }));
  expect(screen.getByText("No wire overlay")).toBeTruthy();
});
