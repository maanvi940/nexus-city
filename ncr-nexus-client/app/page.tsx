"use client";

import dynamic from "next/dynamic";
import { useState, useCallback, useRef } from "react";
import { useLiveBottlenecks } from "@/hooks/useLiveBottlenecks";

const MapView = dynamic(() => import("@/components/MapView"), { ssr: false });
const InterventionSidebar = dynamic(() => import("@/components/InterventionSidebar"), { ssr: false });

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:3001";
const WS_URL = process.env.NEXT_PUBLIC_WS_URL || "ws://localhost:3001";

/** Pin placed on the map by the user */
export interface MapPin {
    lon: number;
    lat: number;
    nearestEdgeId: string | null;
}

/** What the backend parsed from the user's prompt */
export interface ParsedResult {
    action: string;
    laneCount: number;
    speedKph: number;
    vehicleCount: number;
    capacity: number;
    edgeId: string;
    description: string;
}

export default function DashboardPage() {
    // ── State ──────────────────────────────────────────────────────────────
    const [pin, setPin] = useState<MapPin | null>(null);
    const [isSimulating, setIsSimulating] = useState(false);
    const [parsedResult, setParsedResult] = useState<ParsedResult | null>(null);

    const simTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    // Live hotspot data via WebSocket
    const { hotspots, connectionStatus, lastUpdated, meta } =
        useLiveBottlenecks(WS_URL + "/live");

    // ── Drop a pin on the map ──────────────────────────────────────────────
    const handleMapClick = useCallback((lon: number, lat: number, nearestEdgeId: string | null) => {
        setPin({ lon, lat, nearestEdgeId });
        setParsedResult(null);  // clear old results when re-pinning
    }, []);

    // ── Submit a natural-language prompt ───────────────────────────────────
    const handlePromptSubmit = useCallback(
        async (prompt: string) => {
            if (!pin) return false;

            if (simTimeoutRef.current) clearTimeout(simTimeoutRef.current);
            setIsSimulating(true);
            setParsedResult(null);

            try {
                const res = await fetch(`${API_URL}/api/prompt`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        prompt,
                        pin: {
                            lon: pin.lon,
                            lat: pin.lat,
                            nearestEdgeId: pin.nearestEdgeId,
                        },
                    }),
                });

                if (!res.ok) throw new Error(await res.text());

                const data = await res.json();
                if (data.parsed) setParsedResult(data.parsed);

                // Safety timeout: clear simulating state after 20s
                simTimeoutRef.current = setTimeout(() => setIsSimulating(false), 20_000);
                return true;
            } catch (err) {
                console.error("Prompt submission failed:", err);
                setIsSimulating(false);
                return false;
            }
        },
        [pin]
    );

    // ── Quick delete at pin ────────────────────────────────────────────────
    const handleDeletePin = useCallback(async () => {
        if (!pin?.nearestEdgeId) return false;

        if (simTimeoutRef.current) clearTimeout(simTimeoutRef.current);
        setIsSimulating(true);

        try {
            const res = await fetch(`${API_URL}/api/intervention`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    edgeId: pin.nearestEdgeId,
                    action: "delete-road",
                    autoSimulate: true,
                }),
            });
            if (!res.ok) throw new Error(await res.text());
            setParsedResult({ action: "delete-road", laneCount: 0, speedKph: 0, vehicleCount: 0, capacity: 0, edgeId: pin.nearestEdgeId, description: "Delete pinned road" });
            simTimeoutRef.current = setTimeout(() => setIsSimulating(false), 20_000);
            return true;
        } catch (err) {
            console.error("Delete failed:", err);
            setIsSimulating(false);
            return false;
        }
    }, [pin]);

    // Clear simulating when new results arrive via WebSocket
    const prevHotspotsRef = useRef(hotspots.length);
    if (hotspots.length !== prevHotspotsRef.current) {
        prevHotspotsRef.current = hotspots.length;
        if (isSimulating) setIsSimulating(false);
    }

    return (
        <div className="app-shell">
            {/* ── Header ─────────────────────────────────────────────── */}
            <header className="app-header">
                <div className="logo">
                    <div className="logo-mark">Nx</div>
                    <div className="logo-text">
                        <span className="logo-title">NCR-NEXUS</span>
                        <span className="logo-subtitle">Twin-City Causal Traffic Brain</span>
                    </div>
                </div>

                <div className="header-status">
                    {pin && (
                        <div className="status-pill" style={{ borderColor: "rgba(0,229,160,0.5)" }}>
                            📍 <span style={{ color: "var(--success)", fontSize: 10 }}>
                                {pin.lat.toFixed(4)}, {pin.lon.toFixed(4)}
                            </span>
                        </div>
                    )}

                    {isSimulating && (
                        <div className="status-pill" style={{ borderColor: "rgba(255,140,0,0.5)" }}>
                            <span className="status-dot warn" />
                            <span style={{ color: "var(--warn)", fontSize: 10 }}>SIMULATING</span>
                        </div>
                    )}

                    {meta?.vehicleCount > 0 && (
                        <div className="status-pill">
                            <span style={{ color: "var(--text-muted)", fontSize: 10 }}>Vehicles:</span>
                            <span style={{ color: "var(--accent)" }}>{meta.vehicleCount}</span>
                        </div>
                    )}

                    {lastUpdated && (
                        <div className="status-pill">
                            <span style={{ color: "var(--text-muted)", fontSize: 10 }}>Last:</span>
                            {new Date(lastUpdated).toLocaleTimeString("en-IN")}
                        </div>
                    )}

                    <div className="status-pill">
                        <span className={`status-dot ${connectionStatus === "connected" ? "" :
                                connectionStatus === "connecting" ? "warn" : "error"
                            }`} />
                        {connectionStatus === "connected" ? "LIVE" :
                            connectionStatus === "connecting" ? "CONNECTING…" : "OFFLINE"}
                    </div>

                    <div className="status-pill">
                        <span style={{ color: "var(--text-muted)", fontSize: 10 }}>Hotspots:</span>
                        <span style={{ color: hotspots.length > 0 ? "var(--accent)" : "var(--text-secondary)" }}>
                            {hotspots.length}
                        </span>
                    </div>
                </div>
            </header>

            {/* ── Body ───────────────────────────────────────────────── */}
            <div className="app-body">
                <InterventionSidebar
                    pin={pin}
                    hotspots={hotspots}
                    isSimulating={isSimulating}
                    parsedResult={parsedResult}
                    meta={meta}
                    onPromptSubmit={handlePromptSubmit}
                    onDeletePin={handleDeletePin}
                    onClearPin={() => { setPin(null); setParsedResult(null); }}
                />

                <div className="map-container">
                    <MapView
                        hotspots={hotspots}
                        pin={pin}
                        onMapClick={handleMapClick}
                    />
                </div>
            </div>
        </div>
    );
}
