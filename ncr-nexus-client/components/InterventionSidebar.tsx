"use client";

import { useState, useRef } from "react";
import type { MapPin, ParsedResult } from "@/app/page";

interface HotspotFeature {
    properties: {
        edge_id: string;
        score: number;
        queue_length_m: number;
        waiting_time_s: number;
        severity: number;
        vehicle_count?: number;
    };
}

interface Props {
    pin: MapPin | null;
    hotspots: HotspotFeature[];
    isSimulating: boolean;
    parsedResult: ParsedResult | null;
    meta: any;
    onPromptSubmit: (prompt: string) => Promise<boolean>;
    onDeletePin: () => Promise<boolean>;
    onClearPin: () => void;
}

const EXAMPLE_PROMPTS = [
    "Build a 4-lane flyover here",
    "Delete this road",
    "Add a 6-lane highway with 80 kmph speed",
    "Close this road for construction",
    "Reduce to 1 lane, 200 cars per hour",
    "Build a bridge connecting to Sector 18",
    "Add an underpass with 40 kmph speed limit",
];

const ACTION_ICONS: Record<string, string> = {
    "add-road": "🛣️",
    "add-flyover": "🌉",
    "delete-road": "🗑️",
    "close": "🚫",
    "reduce": "⬇️",
    "restore": "✅",
};

export default function InterventionSidebar({
    pin,
    hotspots,
    isSimulating,
    parsedResult,
    meta,
    onPromptSubmit,
    onDeletePin,
    onClearPin,
}: Props) {
    const [prompt, setPrompt] = useState("");
    const [feedback, setFeedback] = useState<{ type: "success" | "error"; msg: string } | null>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);

    const handleSubmit = async () => {
        if (!prompt.trim() || !pin) return;
        setFeedback(null);
        const ok = await onPromptSubmit(prompt.trim());
        setFeedback(
            ok
                ? { type: "success", msg: "Prompt understood → simulation running…" }
                : { type: "error", msg: "Failed to process prompt." }
        );
        if (ok) setPrompt("");
    };

    const handleKeyDown = (e: React.KeyboardEvent) => {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            handleSubmit();
        }
    };

    const handleDelete = async () => {
        setFeedback(null);
        const ok = await onDeletePin();
        setFeedback(
            ok
                ? { type: "success", msg: "Road deleted → simulation running…" }
                : { type: "error", msg: "Delete failed." }
        );
    };

    const topHotspots = hotspots
        .slice()
        .sort((a, b) => b.properties.score - a.properties.score)
        .slice(0, 10);

    return (
        <aside className="sidebar">
            {/* ── Header ────────────────────────────────────────── */}
            <div className="sidebar-header">
                <div className="sidebar-title">God Mode</div>
                <p style={{ fontSize: "11px", color: "var(--text-muted)", marginTop: 4 }}>
                    📍 Pin a spot on the map → describe what to build
                </p>
            </div>

            <div className="sidebar-body">

                {/* ── Step 1: Pin location ─────────────────────────── */}
                {!pin ? (
                    <div className="card" style={{ textAlign: "center", padding: "32px 16px", borderStyle: "dashed", borderColor: "rgba(0,229,160,0.3)" }}>
                        <div style={{ fontSize: 40, marginBottom: 8 }}>📍</div>
                        <div style={{ fontSize: 14, fontWeight: 600, color: "var(--text-primary)", marginBottom: 6 }}>
                            Step 1: Pin a Location
                        </div>
                        <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.5 }}>
                            Click anywhere on the map to drop a pin.<br />
                            Then describe what you want to build or change.
                        </div>
                    </div>
                ) : (
                    <>
                        {/* ── Pin info card ──────────────────────────────── */}
                        <div className="card" style={{ borderColor: "rgba(0,229,160,0.35)" }}>
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                                <div className="card-label">📍 Pinned Location</div>
                                <button
                                    onClick={onClearPin}
                                    style={{ background: "none", border: "none", color: "var(--text-muted)", cursor: "pointer", fontSize: 11 }}
                                >
                                    ✕ Clear
                                </button>
                            </div>
                            <div style={{ fontFamily: "var(--font-mono)", fontSize: 12, color: "var(--success)", marginTop: 4 }}>
                                {pin.lat.toFixed(5)}°N, {pin.lon.toFixed(5)}°E
                            </div>
                            {pin.nearestEdgeId && (
                                <div style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 4 }}>
                                    Nearest edge: <span style={{ color: "var(--text-secondary)" }}>{pin.nearestEdgeId}</span>
                                </div>
                            )}
                        </div>

                        {/* ── Prompt input ────────────────────────────────── */}
                        <div className="card" style={{ borderColor: "rgba(255,45,79,0.25)" }}>
                            <div className="card-label">Step 2: Describe Your Change</div>
                            <textarea
                                ref={inputRef}
                                className="form-input"
                                style={{
                                    minHeight: 72,
                                    resize: "vertical",
                                    fontFamily: "var(--font-sans)",
                                    fontSize: 13,
                                    lineHeight: 1.5,
                                    marginTop: 6,
                                }}
                                placeholder='e.g. "Build a 4-lane flyover here" or "200 cars pass here, delete this road"'
                                value={prompt}
                                onChange={(e) => setPrompt(e.target.value)}
                                onKeyDown={handleKeyDown}
                                disabled={isSimulating}
                            />

                            {/* Example prompts */}
                            <div style={{ marginTop: 8, display: "flex", flexWrap: "wrap", gap: 4 }}>
                                {EXAMPLE_PROMPTS.slice(0, 4).map((ex) => (
                                    <button
                                        key={ex}
                                        className="btn btn-ghost"
                                        style={{ fontSize: 9, padding: "3px 6px", width: "auto", flex: "0 0 auto" }}
                                        onClick={() => { setPrompt(ex); inputRef.current?.focus(); }}
                                    >
                                        {ex}
                                    </button>
                                ))}
                            </div>

                            <button
                                className="btn btn-primary"
                                style={{ marginTop: 10 }}
                                onClick={handleSubmit}
                                disabled={isSimulating || !prompt.trim()}
                            >
                                {isSimulating ? "⏳ Simulating…" : "⚡ Run Simulation"}
                            </button>
                        </div>

                        {/* ── Quick delete button ─────────────────────────── */}
                        {pin.nearestEdgeId && (
                            <button
                                className="btn btn-ghost"
                                style={{ color: "var(--accent)", borderColor: "rgba(255,45,79,0.3)" }}
                                onClick={handleDelete}
                                disabled={isSimulating}
                            >
                                🗑️ Delete Pinned Road & Simulate
                            </button>
                        )}
                    </>
                )}

                {/* ── Feedback ─────────────────────────────────────── */}
                {feedback && (
                    <div
                        className="alert-banner"
                        style={{
                            margin: "12px 0",
                            borderColor: feedback.type === "success" ? "rgba(0,229,160,0.4)" : "rgba(255,45,79,0.4)",
                            background: feedback.type === "success" ? "rgba(0,229,160,0.08)" : "var(--accent-dim)",
                            color: feedback.type === "success" ? "var(--success)" : "#ff8fa3",
                        }}
                    >
                        {feedback.type === "success" ? "✓" : "✗"} {feedback.msg}
                    </div>
                )}

                {/* ── Parsed interpretation ───────────────────────── */}
                {parsedResult && (
                    <div className="card" style={{ borderColor: "rgba(77,171,247,0.3)" }}>
                        <div className="card-label">🧠 Interpreted As</div>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6 }}>
                            <span style={{ fontSize: 22 }}>{ACTION_ICONS[parsedResult.action] || "❓"}</span>
                            <div>
                                <div style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)", textTransform: "capitalize" }}>
                                    {parsedResult.action.replace("-", " ")}
                                </div>
                                <div style={{ fontSize: 10, color: "var(--text-muted)" }}>
                                    {parsedResult.description}
                                </div>
                            </div>
                        </div>

                        <div className="divider" />

                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                            {parsedResult.laneCount > 0 && (
                                <div>
                                    <div style={{ fontSize: 9, color: "var(--text-muted)", textTransform: "uppercase", letterSpacing: 1 }}>Lanes</div>
                                    <div style={{ fontSize: 16, fontWeight: 700, fontFamily: "var(--font-mono)" }}>{parsedResult.laneCount}</div>
                                </div>
                            )}
                            {parsedResult.speedKph > 0 && (
                                <div>
                                    <div style={{ fontSize: 9, color: "var(--text-muted)", textTransform: "uppercase", letterSpacing: 1 }}>Speed</div>
                                    <div style={{ fontSize: 16, fontWeight: 700, fontFamily: "var(--font-mono)" }}>{parsedResult.speedKph}<span style={{ fontSize: 9, fontWeight: 400 }}> km/h</span></div>
                                </div>
                            )}
                            {parsedResult.vehicleCount > 0 && (
                                <div>
                                    <div style={{ fontSize: 9, color: "var(--text-muted)", textTransform: "uppercase", letterSpacing: 1 }}>Traffic</div>
                                    <div style={{ fontSize: 16, fontWeight: 700, fontFamily: "var(--font-mono)", color: "var(--warn)" }}>{parsedResult.vehicleCount}<span style={{ fontSize: 9, fontWeight: 400 }}> vehicles</span></div>
                                </div>
                            )}
                            {parsedResult.capacity > 0 && parsedResult.capacity < 1 && (
                                <div>
                                    <div style={{ fontSize: 9, color: "var(--text-muted)", textTransform: "uppercase", letterSpacing: 1 }}>Capacity</div>
                                    <div style={{ fontSize: 16, fontWeight: 700, fontFamily: "var(--font-mono)" }}>{Math.round(parsedResult.capacity * 100)}%</div>
                                </div>
                            )}
                        </div>
                    </div>
                )}

                {/* ── Simulation meta (from GeoJSON) ──────────────── */}
                {meta?.description && !parsedResult && (
                    <div className="card">
                        <div className="card-label">Last Simulation</div>
                        <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>{meta.description}</div>
                        {meta.vehicleCount > 0 && (
                            <div style={{ fontSize: 11, color: "var(--warn)", marginTop: 4 }}>
                                🚗 {meta.vehicleCount} vehicles injected
                            </div>
                        )}
                    </div>
                )}

                <div className="divider" />

                {/* ── Live bottleneck list ────────────────────────── */}
                <div className="section-heading">
                    Simulation Results
                    {topHotspots.length > 0 && (
                        <span style={{
                            marginLeft: 8, background: "var(--accent-dim)",
                            color: "var(--accent)", fontSize: 9, padding: "2px 6px",
                            borderRadius: 4, fontWeight: 700,
                        }}>
                            {topHotspots.length} bottlenecks
                        </span>
                    )}
                </div>

                {topHotspots.length === 0 ? (
                    <div style={{ fontSize: 11, color: "var(--text-muted)", textAlign: "center", padding: "16px 0" }}>
                        Pin a location and describe a change to see what happens.
                    </div>
                ) : (
                    topHotspots.map((f, i) => {
                        const p = f.properties;
                        return (
                            <div className="hotspot-item" key={p.edge_id}>
                                <span className="hotspot-rank">#{i + 1}</span>
                                <div style={{ flex: 1 }}>
                                    <div style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-secondary)", marginBottom: 4 }}>
                                        Edge {p.edge_id}
                                    </div>
                                    <div className="hotspot-bar-wrap">
                                        <div className="hotspot-bar" style={{ width: `${(p.severity * 100).toFixed(0)}%` }} />
                                    </div>
                                </div>
                                <span className="hotspot-score">{p.score.toFixed(0)}</span>
                            </div>
                        );
                    })
                )}

                {topHotspots.length > 0 && (
                    <>
                        <div className="divider" />
                        <div style={{ display: "flex", gap: 8 }}>
                            <div className="card" style={{ flex: 1, marginBottom: 0 }}>
                                <div className="card-label">Max Queue</div>
                                <div className="card-value" style={{ fontSize: 18, color: "var(--accent)" }}>
                                    {Math.round(Math.max(...topHotspots.map((f) => f.properties.queue_length_m)))}
                                    <span style={{ fontSize: 10, color: "var(--text-muted)", marginLeft: 2 }}>m</span>
                                </div>
                            </div>
                            <div className="card" style={{ flex: 1, marginBottom: 0 }}>
                                <div className="card-label">Max Wait</div>
                                <div className="card-value" style={{ fontSize: 18, color: "var(--warn)" }}>
                                    {Math.round(Math.max(...topHotspots.map((f) => f.properties.waiting_time_s)))}
                                    <span style={{ fontSize: 10, color: "var(--text-muted)", marginLeft: 2 }}>s</span>
                                </div>
                            </div>
                        </div>
                    </>
                )}

            </div>
        </aside>
    );
}
