/**
 * api-gateway/src/index.js
 * ========================
 * NCR-Nexus API Gateway
 *
 * Exposes:
 *   POST /api/intervention  → validates payload → publishes to Kafka topic "InterventionRequested"
 *   GET  /api/bottlenecks   → reads "hotspots:latest" from Redis → returns GeoJSON
 *   GET  /health            → liveness probe
 *   WS   /live              → WebSocket — subscribes to Kafka "TrafficHotspots", fans out to clients
 */

require("dotenv").config();

const express = require("express");
const http = require("http");
const WebSocket = require("ws");
const { Kafka } = require("kafkajs");
const Redis = require("ioredis");
const Joi = require("joi");
const { v4: uuidv4 } = require("uuid");

// ─── Config ──────────────────────────────────────────────────────────────────
const PORT = parseInt(process.env.PORT || "3001", 10);
const KAFKA_BROKER = process.env.KAFKA_BROKER || "localhost:9092";
const REDIS_URL = process.env.REDIS_URL || "redis://localhost:6379";

const TOPIC_INTERVENTION = "InterventionRequested";
const TOPIC_HOTSPOTS = "TrafficHotspots";

// ─── Kafka ────────────────────────────────────────────────────────────────────
const kafka = new Kafka({
    clientId: "ncr-api-gateway",
    brokers: [KAFKA_BROKER],
    retry: { retries: 10, initialRetryTime: 500 },
});

const producer = kafka.producer();
const consumer = kafka.consumer({ groupId: "api-gateway-hotspot-consumer" });

// ─── Redis ────────────────────────────────────────────────────────────────────
const redis = new Redis(REDIS_URL, {
    maxRetriesPerRequest: 5,
    lazyConnect: false,
});

redis.on("error", (err) => console.error("[Redis] Error:", err.message));

// ─── Express App ──────────────────────────────────────────────────────────────
const app = express();
const server = http.createServer(app);

app.use(express.json());

// CORS — allow Next.js frontend on any port during dev
app.use((req, res, next) => {
    res.setHeader("Access-Control-Allow-Origin", "*");
    res.setHeader("Access-Control-Allow-Methods", "GET,POST,OPTIONS");
    res.setHeader("Access-Control-Allow-Headers", "Content-Type");
    if (req.method === "OPTIONS") return res.sendStatus(204);
    next();
});

// ─── Validation schemas ───────────────────────────────────────────────────────

// Standard intervention (close, reduce, restore an existing road)
const interventionSchema = Joi.object({
    edgeId: Joi.alternatives().try(Joi.string(), Joi.number()).required(),
    action: Joi.string().valid("close", "reduce", "restore", "add-road", "add-flyover", "delete-road").required(),
    capacity: Joi.number().min(0).max(1).default(0),
    laneCount: Joi.number().integer().min(0).optional(),
    speedKph: Joi.number().min(0).max(200).optional(),
    note: Joi.string().max(200).optional(),
    // Geometry for add-road / add-flyover (array of [lon, lat] coordinate pairs)
    coordinates: Joi.array().items(
        Joi.array().length(2).items(Joi.number())
    ).min(2).optional(),
    // Auto-sim flag: if true, the simulation-engine immediately re-runs
    autoSimulate: Joi.boolean().default(true),
});

// Batch intervention: submit multiple changes at once (e.g. user draws a flyover
// AND closes an old road in the same edit session)
const batchSchema = Joi.object({
    interventions: Joi.array().items(interventionSchema).min(1).max(20).required(),
    autoSimulate: Joi.boolean().default(true),
});

// ─── REST Routes ──────────────────────────────────────────────────────────────

/**
 * POST /api/intervention
 * Body: { edgeId, action, capacity?, coordinates?, autoSimulate? }
 * Publishes an intervention command to the "InterventionRequested" Kafka topic.
 * 
 * Supported actions:
 *   close       — block all traffic on the edge
 *   reduce      — reduce capacity to a fraction (0–1)
 *   restore     — re-open a previously closed edge
 *   add-road    — user drew a new road segment on the map (coordinates required)
 *   add-flyover — user drew a flyover (coordinates required, elevated edge)
 *   delete-road — permanently remove a road from the network
 */
app.post("/api/intervention", async (req, res) => {
    const { error, value } = interventionSchema.validate(req.body);
    if (error) {
        return res.status(400).json({ error: error.details[0].message });
    }

    // Validate that add-road / add-flyover actions include coordinates
    if (["add-road", "add-flyover"].includes(value.action) && !value.coordinates) {
        return res.status(400).json({
            error: `Action "${value.action}" requires a "coordinates" array of [lon, lat] pairs.`,
        });
    }

    const message = {
        interventionId: uuidv4(),
        timestamp: new Date().toISOString(),
        ...value,
    };

    try {
        await producer.send({
            topic: TOPIC_INTERVENTION,
            messages: [{ key: String(value.edgeId), value: JSON.stringify(message) }],
        });
        console.log(
            `[Kafka] Published intervention: edgeId=${value.edgeId} action=${value.action}` +
            (value.coordinates ? ` (${value.coordinates.length} points)` : "")
        );
        return res.status(202).json({ status: "accepted", interventionId: message.interventionId });
    } catch (err) {
        console.error("[Kafka] Publish error:", err.message);
        return res.status(503).json({ error: "Message broker unavailable. Try again." });
    }
});

/**
 * POST /api/intervention/batch
 * Body: { interventions: [...], autoSimulate: true }
 * Submit multiple interventions at once. The simulation-engine receives all
 * of them and runs a single combined simulation step.
 */
app.post("/api/intervention/batch", async (req, res) => {
    const { error, value } = batchSchema.validate(req.body);
    if (error) {
        return res.status(400).json({ error: error.details[0].message });
    }

    const batchId = uuidv4();
    const messages = value.interventions.map((intv) => ({
        key: String(intv.edgeId),
        value: JSON.stringify({
            interventionId: uuidv4(),
            batchId,
            timestamp: new Date().toISOString(),
            autoSimulate: value.autoSimulate,
            ...intv,
        }),
    }));

    try {
        await producer.send({ topic: TOPIC_INTERVENTION, messages });
        console.log(`[Kafka] Published batch of ${messages.length} interventions (batchId=${batchId})`);
        return res.status(202).json({
            status: "accepted",
            batchId,
            count: messages.length,
        });
    } catch (err) {
        console.error("[Kafka] Batch publish error:", err.message);
        return res.status(503).json({ error: "Message broker unavailable. Try again." });
    }
});

// ─── Prompt-based intervention ────────────────────────────────────────────────
const { parsePrompt } = require("./promptParser");

/**
 * POST /api/prompt
 * Body: { prompt: string, pin: { lon, lat, nearestEdgeId? } }
 *
 * Accepts a natural-language description like "Build a 4-lane flyover here"
 * along with the pinned coordinates. Parses the prompt into a structured
 * intervention and publishes it to Kafka.
 *
 * Response includes the parsed interpretation so the frontend can show
 * the user what was understood.
 */
app.post("/api/prompt", async (req, res) => {
    const { prompt, pin } = req.body;

    if (!prompt || typeof prompt !== "string" || prompt.trim().length === 0) {
        return res.status(400).json({ error: "A prompt string is required." });
    }
    if (!pin || typeof pin.lon !== "number" || typeof pin.lat !== "number") {
        return res.status(400).json({ error: "A pin location { lon, lat } is required." });
    }

    // Parse the natural language prompt
    const parsed = parsePrompt(prompt.trim(), pin);

    const message = {
        interventionId: uuidv4(),
        timestamp: new Date().toISOString(),
        source: "prompt",
        ...parsed,
    };

    try {
        await producer.send({
            topic: TOPIC_INTERVENTION,
            messages: [{ key: String(parsed.edgeId), value: JSON.stringify(message) }],
        });

        console.log(
            `[Prompt] "${prompt}" → action=${parsed.action} lanes=${parsed.laneCount} ` +
            `speed=${parsed.speedKph} vehicles=${parsed.vehicleCount}`
        );

        return res.status(202).json({
            status: "accepted",
            interventionId: message.interventionId,
            parsed: {
                action: parsed.action,
                laneCount: parsed.laneCount,
                speedKph: parsed.speedKph,
                vehicleCount: parsed.vehicleCount,
                capacity: parsed.capacity,
                edgeId: parsed.edgeId,
                description: parsed.description,
            },
        });
    } catch (err) {
        console.error("[Kafka] Prompt publish error:", err.message);
        return res.status(503).json({ error: "Message broker unavailable." });
    }
});

/**
 * GET /api/bottlenecks
 * Returns the latest hotspot GeoJSON from Redis (written by simulation-engine).
 */
app.get("/api/bottlenecks", async (req, res) => {
    try {
        const raw = await redis.get("hotspots:latest");
        if (!raw) {
            return res.status(200).json({
                type: "FeatureCollection",
                features: [],
                meta: { message: "No simulation data yet. Trigger an intervention first." },
            });
        }
        res.setHeader("Content-Type", "application/json");
        return res.status(200).send(raw);
    } catch (err) {
        console.error("[Redis] Read error:", err.message);
        return res.status(503).json({ error: "Cache unavailable." });
    }
});

/**
 * GET /health
 * Liveness probe for Docker health-check.
 */
app.get("/health", (req, res) => res.json({ status: "ok", service: "api-gateway" }));

// ─── WebSocket Server ─────────────────────────────────────────────────────────
const wss = new WebSocket.Server({ server, path: "/live" });

/** Set of connected WebSocket clients */
const clients = new Set();

wss.on("connection", (ws, req) => {
    clients.add(ws);
    const ip = req.socket.remoteAddress;
    console.log(`[WS] Client connected: ${ip}  (total: ${clients.size})`);

    ws.on("close", () => {
        clients.delete(ws);
        console.log(`[WS] Client disconnected (total: ${clients.size})`);
    });

    ws.on("error", (err) => {
        console.error("[WS] Error:", err.message);
        clients.delete(ws);
    });

    // Send latest snapshot immediately on connect
    redis.get("hotspots:latest").then((raw) => {
        if (raw && ws.readyState === WebSocket.OPEN) {
            ws.send(raw);
        }
    }).catch(() => { });
});

/** Fan out a message to all connected WebSocket clients */
function broadcast(payload) {
    const str = typeof payload === "string" ? payload : JSON.stringify(payload);
    for (const client of clients) {
        if (client.readyState === WebSocket.OPEN) {
            client.send(str);
        }
    }
}

// ─── Kafka Consumer (TrafficHotspots → WebSocket broadcast) ──────────────────
async function startKafkaConsumer() {
    await consumer.connect();
    await consumer.subscribe({ topic: TOPIC_HOTSPOTS, fromBeginning: false });
    await consumer.run({
        eachMessage: async ({ topic, partition, message }) => {
            const payload = message.value?.toString();
            if (!payload) return;
            console.log(`[Kafka] Received hotspot update (${Buffer.byteLength(payload)} bytes)`);
            broadcast(payload);
        },
    });
    console.log(`[Kafka] Consumer subscribed to topic: ${TOPIC_HOTSPOTS}`);
}

// ─── Bootstrap ────────────────────────────────────────────────────────────────
async function bootstrap() {
    try {
        await producer.connect();
        console.log("[Kafka] Producer connected.");
        await startKafkaConsumer();
        server.listen(PORT, () => {
            console.log(`\n[NCR-Nexus API Gateway] Listening on http://localhost:${PORT}`);
            console.log(`  REST  →  POST /api/intervention`);
            console.log(`         GET  /api/bottlenecks`);
            console.log(`  WS    →  ws://localhost:${PORT}/live\n`);
        });
    } catch (err) {
        console.error("[Bootstrap] Fatal error:", err);
        process.exit(1);
    }
}

// Graceful shutdown
process.on("SIGTERM", async () => {
    console.log("[Shutdown] Closing connections …");
    await producer.disconnect();
    await consumer.disconnect();
    redis.disconnect();
    server.close(() => process.exit(0));
});

bootstrap();
