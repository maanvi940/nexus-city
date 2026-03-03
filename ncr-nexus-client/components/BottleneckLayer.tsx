"use client";

import { ScatterplotLayer } from "@deck.gl/layers";

/**
 * BottleneckLayer
 * ===============
 * Returns an animated ScatterplotLayer that renders glowing pulsing red
 * circles at the centroids of the top-50 worst bottleneck locations.
 *
 * Animation: the radiusScale is varied externally with requestAnimationFrame
 * inside the parent MapView component. Each bottleneck circle pulses
 * outward at a speed proportional to its severity score.
 *
 * Colour mapping:
 *   severity 0.0 → amber  (255, 140, 0)
 *   severity 1.0 → red    (255, 45,  79)
 */

interface HotspotPoint {
    position: [number, number];
    severity: number;    // 0–1
    score: number;
    edge_id: string;
}

let animFrame = 0;
if (typeof window !== "undefined") {
    const tick = () => {
        animFrame = (animFrame + 1) % 120;   // 0–119 cycle
        requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
}

export function BottleneckLayer({ data }: { data: HotspotPoint[] }) {
    // Pulse factor: oscillates 0→1→0 over 120 frames
    const pulse = typeof window !== "undefined"
        ? 0.5 + 0.5 * Math.sin((animFrame / 120) * 2 * Math.PI)
        : 0.5;

    return new ScatterplotLayer({
        id: "bottleneck-scatter",
        data,
        pickable: true,
        opacity: 0.88,
        stroked: true,
        filled: true,
        radiusUnits: "meters",
        getPosition: (d: HotspotPoint) => d.position,
        getRadius: (d: HotspotPoint) => 60 + d.severity * 120 + pulse * 80,
        getFillColor: (d: HotspotPoint) => {
            const sev = d.severity;
            const r = 255;
            const g = Math.round(140 * (1 - sev));   // amber → red
            const b = Math.round(79 * sev);
            const a = Math.round(120 + pulse * 80);
            return [r, g, b, a];
        },
        getLineColor: (d: HotspotPoint) => {
            const sev = d.severity;
            return [255, Math.round(140 * (1 - sev)), Math.round(79 * sev), 220];
        },
        getLineWidth: 2,
        lineWidthUnits: "pixels",
        updateTriggers: {
            getRadius: [animFrame],
            getFillColor: [animFrame],
        },
    });
}
