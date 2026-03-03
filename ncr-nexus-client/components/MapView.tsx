"use client";

import { useCallback } from "react";
import DeckGL from "@deck.gl/react";
import { GeoJsonLayer, ScatterplotLayer, TextLayer } from "@deck.gl/layers";
import { Map } from "react-map-gl/maplibre";
import "maplibre-gl/dist/maplibre-gl.css";
import { BottleneckLayer } from "./BottleneckLayer";
import type { MapPin } from "@/app/page";

const MAPTILER_KEY = process.env.NEXT_PUBLIC_MAPTILER_KEY || "";
const MAP_STYLE = `https://api.maptiler.com/maps/dataviz-dark/style.json?key=${MAPTILER_KEY}`;

const INITIAL_VIEW = {
    longitude: 77.433,
    latitude: 28.625,
    zoom: 11.5,
    pitch: 35,
    bearing: -8,
    transitionDuration: 800,
};

interface MapViewProps {
    hotspots: any[];
    pin: MapPin | null;
    onMapClick: (lon: number, lat: number, nearestEdgeId: string | null) => void;
}

export default function MapView({ hotspots, pin, onMapClick }: MapViewProps) {

    // ── Click handler: drop a pin wherever the user clicks ─────────────────
    const handleClick = useCallback(
        (info: any) => {
            // If user clicked on a road feature, capture its edge_id as nearest
            const nearestEdgeId = info?.object?.properties?.edge_id ?? null;
            const [lon, lat] = info.coordinate || [0, 0];
            if (lon && lat) {
                onMapClick(lon, lat, nearestEdgeId);
            }
        },
        [onMapClick]
    );

    // ── Road network layer ─────────────────────────────────────────────────
    const roadLayer = new GeoJsonLayer({
        id: "road-network",
        data: "/api/road-network",
        stroked: true,
        filled: false,
        getLineColor: [255, 255, 255, 22],
        getLineWidth: 1.5,
        lineWidthMinPixels: 1,
        pickable: true,
        autoHighlight: true,
        highlightColor: [77, 171, 247, 200],
    });

    // ── Hotspot GeoJson overlay ────────────────────────────────────────────
    const hotspotGeoLayer = new GeoJsonLayer({
        id: "hotspot-geo",
        data: { type: "FeatureCollection", features: hotspots },
        stroked: true,
        filled: false,
        getLineColor: (f: any) => {
            const sev = f.properties?.severity ?? 0;
            return [255, Math.round(140 - sev * 140), Math.round(sev * 79), Math.round(180 + sev * 75)];
        },
        getLineWidth: (f: any) => 3 + (f.properties?.severity ?? 0) * 5,
        lineWidthMinPixels: 2,
        pickable: true,
        updateTriggers: { getLineColor: hotspots, getLineWidth: hotspots },
    });

    // ── Animated hotspot scatter ───────────────────────────────────────────
    const scatterData = hotspots.map((f: any) => {
        const coords = f.geometry?.coordinates;
        const center = f.geometry?.type === "Point"
            ? coords
            : Array.isArray(coords) && coords.length > 0
                ? coords[Math.floor(coords.length / 2)]
                : [77.43, 28.62];
        return {
            position: center,
            severity: f.properties?.severity ?? 0,
            score: f.properties?.score ?? 0,
            edge_id: f.properties?.edge_id ?? "",
        };
    });

    // ── Pin marker layer (dropped pin) ─────────────────────────────────────
    const pinLayers: any[] = [];
    if (pin) {
        // Outer glow ring
        pinLayers.push(new ScatterplotLayer({
            id: "pin-glow",
            data: [{ position: [pin.lon, pin.lat] }],
            pickable: false,
            filled: true,
            radiusUnits: "meters",
            getPosition: (d: any) => d.position,
            getRadius: 150,
            getFillColor: [0, 229, 160, 40],
        }));

        // Middle ring
        pinLayers.push(new ScatterplotLayer({
            id: "pin-ring",
            data: [{ position: [pin.lon, pin.lat] }],
            pickable: false,
            filled: true,
            stroked: true,
            radiusUnits: "meters",
            getPosition: (d: any) => d.position,
            getRadius: 60,
            getFillColor: [0, 229, 160, 70],
            getLineColor: [0, 229, 160, 200],
            getLineWidth: 3,
            lineWidthUnits: "pixels",
        }));

        // Center dot
        pinLayers.push(new ScatterplotLayer({
            id: "pin-center",
            data: [{ position: [pin.lon, pin.lat] }],
            pickable: false,
            filled: true,
            radiusUnits: "pixels",
            getPosition: (d: any) => d.position,
            getRadius: 7,
            getFillColor: [0, 229, 160, 255],
        }));

        // Label
        pinLayers.push(new TextLayer({
            id: "pin-label",
            data: [{ position: [pin.lon, pin.lat], text: "📍 PINNED" }],
            getPosition: (d: any) => d.position,
            getText: (d: any) => d.text,
            getSize: 13,
            getColor: [0, 229, 160, 255],
            getPixelOffset: [0, -24],
            fontFamily: "Inter, sans-serif",
            fontWeight: 700,
            getTextAnchor: "middle",
            getAlignmentBaseline: "bottom",
        }));
    }

    const layers = [
        roadLayer,
        hotspotGeoLayer,
        BottleneckLayer({ data: scatterData }),
        ...pinLayers,
    ];

    return (
        <DeckGL
            initialViewState={INITIAL_VIEW}
            controller={true}
            layers={layers}
            onClick={handleClick}
            getCursor={() => "crosshair"}
            style={{ width: "100%", height: "100%" }}
            getTooltip={({ object }: any) => {
                if (!object?.properties) return null;
                const p = object.properties;
                return {
                    html: `
            <div style="font-family:monospace;font-size:11px;line-height:1.6;padding:4px 0;">
              <b style="color:#ff2d4f">Edge ${p.edge_id}</b><br/>
              Score: <b>${p.score ?? "—"}</b><br/>
              Queue: ${p.queue_length_m ?? "—"} m<br/>
              Wait:  ${p.waiting_time_s ?? "—"} s<br/>
              Vehicles: ${p.vehicle_count ?? "—"}<br/>
              Severity: ${((p.severity ?? 0) * 100).toFixed(0)}%
            </div>
          `,
                    style: {
                        background: "#16162a",
                        border: "1px solid rgba(255,45,79,0.4)",
                        color: "#f0f0f8",
                        borderRadius: "6px",
                        padding: "8px 12px",
                    },
                };
            }}
        >
            <Map
                mapStyle={MAP_STYLE}
                attributionControl={false}
                reuseMaps
            />
        </DeckGL>
    );
}
