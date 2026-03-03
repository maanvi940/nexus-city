/**
 * api-gateway/src/promptParser.js
 * ================================
 * Parses natural-language prompts into structured intervention commands.
 *
 * The user pins a location on the map, then types something like:
 *   "Build a 4-lane flyover here"
 *   "Delete this road"
 *   "Add a highway with 80 kmph speed limit"
 *   "Close this intersection for construction"
 *   "Reduce to 1 lane"
 *
 * The parser extracts:
 *   action       → add-road | add-flyover | delete-road | close | reduce | restore
 *   laneCount    → integer  (if mentioned)
 *   speedKph     → integer  (if mentioned)
 *   capacity     → 0–1      (for reduce)
 *   vehicleCount → integer  (if the user says "200 cars" etc.)
 *   description  → original prompt text
 */

// ─── Keyword → Action mapping ────────────────────────────────────────────────
const ACTION_PATTERNS = [
    // Flyover / overpass / elevated
    { regex: /\b(flyover|overpass|elevated|bridge|ramp)\b/i, action: "add-flyover" },
    // Tunnel / underpass
    { regex: /\b(tunnel|underpass|subway)\b/i, action: "add-road" },
    // Build / add / construct / new road
    { regex: /\b(build|add|construct|create|new|make|extend|connect)\b.*\b(road|highway|route|lane|street|path|link)\b/i, action: "add-road" },
    { regex: /\b(build|add|construct|create|new|make)\b/i, action: "add-road" },
    // Delete / remove / demolish / tear down
    { regex: /\b(delete|remove|demolish|tear\s*down|destroy|clear|erase)\b/i, action: "delete-road" },
    // Close / block / shut
    { regex: /\b(close|block|shut|barricade|seal)\b/i, action: "close" },
    // Reduce / limit / narrow / restrict
    { regex: /\b(reduce|limit|narrow|restrict|slow|decrease)\b/i, action: "reduce" },
    // Open / restore / reopen
    { regex: /\b(open|restore|reopen|unblock|re-open)\b/i, action: "restore" },
];

// ─── Number extractors ───────────────────────────────────────────────────────
const LANE_REGEX = /(\d+)\s*-?\s*lane/i;
const SPEED_REGEX = /(\d+)\s*(?:kmph|km\/h|kph|km\s*per\s*h)/i;
const VEHICLE_REGEX = /(\d+)\s*(?:cars?|vehicles?|trucks?|vph|per\s*hour)/i;
const CAPACITY_REGEX = /(?:to\s+)?(\d+)\s*%/i;

/**
 * Parse a natural-language user prompt into a structured intervention payload.
 *
 * @param {string} prompt  - The user's text input
 * @param {object} pin     - { lon, lat, nearestEdgeId }
 * @returns {object}       - Structured intervention payload
 */
function parsePrompt(prompt, pin = {}) {
    const result = {
        edgeId: pin.nearestEdgeId || `pin_${Date.now()}`,
        action: "close",       // default
        capacity: 0,
        laneCount: 2,
        speedKph: 60,
        vehicleCount: 0,
        coordinates: pin.lon && pin.lat ? [[pin.lon, pin.lat]] : [],
        autoSimulate: true,
        description: prompt,
        pinLocation: { lon: pin.lon || 0, lat: pin.lat || 0 },
    };

    // ─── Action detection ──────────────────────────────────────────────────
    for (const pattern of ACTION_PATTERNS) {
        if (pattern.regex.test(prompt)) {
            result.action = pattern.action;
            break;
        }
    }

    // ─── Lane count ────────────────────────────────────────────────────────
    const laneMatch = prompt.match(LANE_REGEX);
    if (laneMatch) {
        result.laneCount = Math.min(parseInt(laneMatch[1], 10), 8);
    }

    // ─── Speed ─────────────────────────────────────────────────────────────
    const speedMatch = prompt.match(SPEED_REGEX);
    if (speedMatch) {
        result.speedKph = Math.min(parseInt(speedMatch[1], 10), 200);
    }

    // ─── Vehicle count (for simulation demand) ─────────────────────────────
    const vehMatch = prompt.match(VEHICLE_REGEX);
    if (vehMatch) {
        result.vehicleCount = parseInt(vehMatch[1], 10);
    }

    // ─── Capacity percentage (for reduce) ──────────────────────────────────
    const capMatch = prompt.match(CAPACITY_REGEX);
    if (capMatch) {
        result.capacity = Math.min(parseInt(capMatch[1], 10) / 100, 1.0);
        if (result.action === "close") {
            result.action = "reduce";  // user said a %, so they want reduction not closure
        }
    }

    return result;
}

module.exports = { parsePrompt };
