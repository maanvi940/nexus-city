"use client";

import { useEffect, useRef, useState, useCallback } from "react";

export type ConnectionStatus = "connecting" | "connected" | "disconnected";

interface UseLiveBottlenecksResult {
    hotspots: any[];
    connectionStatus: ConnectionStatus;
    lastUpdated: string | null;
    /** Metadata from the simulation — includes vehicleCount, description, pinLocation */
    meta: any;
}

const RECONNECT_DELAY_MS = 3000;

/**
 * useLiveBottlenecks
 * ==================
 * WebSocket hook that connects to the api-gateway /live endpoint and
 * streams real-time bottleneck GeoJSON updates from the simulation engine.
 *
 * Now also captures the `meta` field from the GeoJSON, which includes:
 *   - vehicleCount (how many user-specified vehicles were injected)
 *   - description  (the original prompt text)
 *   - pinLocation  (the pinned coordinates)
 *   - action       (what was interpreted: add-road, delete-road, etc.)
 */
export function useLiveBottlenecks(url: string): UseLiveBottlenecksResult {
    const [hotspots, setHotspots] = useState<any[]>([]);
    const [connectionStatus, setConnectionStatus] = useState<ConnectionStatus>("connecting");
    const [lastUpdated, setLastUpdated] = useState<string | null>(null);
    const [meta, setMeta] = useState<any>(null);

    const wsRef = useRef<WebSocket | null>(null);
    const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const isMounted = useRef(true);

    const connect = useCallback(() => {
        if (!isMounted.current) return;

        try {
            const ws = new WebSocket(url);
            wsRef.current = ws;
            setConnectionStatus("connecting");

            ws.onopen = () => {
                if (!isMounted.current) return;
                setConnectionStatus("connected");
            };

            ws.onmessage = (event) => {
                if (!isMounted.current) return;
                try {
                    const geojson = JSON.parse(event.data as string);
                    if (geojson?.type === "FeatureCollection" && Array.isArray(geojson.features)) {
                        setHotspots(geojson.features);
                        setLastUpdated(new Date().toISOString());
                        // Capture simulation metadata (vehicleCount, description, etc.)
                        if (geojson.meta) {
                            setMeta(geojson.meta);
                        }
                    }
                } catch (err) {
                    console.warn("[WS] Could not parse message:", err);
                }
            };

            ws.onclose = () => {
                if (!isMounted.current) return;
                setConnectionStatus("disconnected");
                reconnectTimer.current = setTimeout(connect, RECONNECT_DELAY_MS);
            };

            ws.onerror = (err) => {
                console.error("[WS] Error:", err);
                ws.close();
            };
        } catch (err) {
            setConnectionStatus("disconnected");
            reconnectTimer.current = setTimeout(connect, RECONNECT_DELAY_MS);
        }
    }, [url]);

    useEffect(() => {
        isMounted.current = true;
        connect();

        return () => {
            isMounted.current = false;
            if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
            if (wsRef.current) {
                wsRef.current.onclose = null;
                wsRef.current.close();
            }
        };
    }, [connect]);

    return { hotspots, connectionStatus, lastUpdated, meta };
}
