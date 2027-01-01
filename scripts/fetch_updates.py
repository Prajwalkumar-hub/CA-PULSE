const fs = require("fs");
const path = require("path");
const crypto = require("crypto");

const UPDATES_FILE = path.join(__dirname, "..", "updates.json");
const MAX_ITEMS = 60;
const ITEMS_PER_FEED = 5;

const RSS_FEEDS = [
  {
    category: "Income Tax",
    query: "CBDT notification OR circular OR Income Tax Act 2025 India",
    defaultAppliesTo: "Income Tax assessees & tax practitioners",
    defaultClients: ["SME / MSME", "Corporate / Ind AS"]
  },
  {
    category: "GST",
    query: "CBIC GST notification OR GSTN advisory India",
    defaultAppliesTo: "GST registered taxpayers & ERP/compliance teams",
    defaultClients: ["SME / MSME", "Exporters", "Corporate / Ind AS"]
  },
  {
    category: "MCA",
    query: "MCA circular OR Ind AS OR ROC filing extension India",
    defaultAppliesTo: "Companies, LLPs & statutory auditors",
    defaultClients: ["Corporate / Ind AS", "Audit Firms"]
  },
  {
    category: "CA Tech & ICAI",
    query: "ICAI announcement OR Peer Review OR auditing standard India",
    defaultAppliesTo: "Practising CA firms & ICAI members",
    defaultClients: ["Audit Firms"]
  }
];

function decodeHtml(str) {
  return String(str || "")
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function normalizeKey(str) {
  return String(str || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

function formatDateParts(pubDateStr) {
  const d = new Date(pubDateStr);
  const safe = isNaN(d.getTime()) ? new Date() : d;
  const yyyy = safe.getUTCFullYear();
  const mm = String(safe.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(safe.getUTCDate()).padStart(2, "0");
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return {
    iso: `${yyyy}-${mm}-${dd}`,
    label: `${dd} ${months[safe.getUTCMonth()]} ${yyyy}`
  };
}

function extractTag(block, tag) {
  const re = new RegExp(`<${tag}[^>]*>([\\s\\S]*?)<\\/${tag}>`, "i");
  const match = block.match(re);
  return match ? decodeHtml(match[1]) : "";
}

function extractKeywords(title, category) {
  const stop = new Set(["the", "and", "for", "with", "from", "that", "this", "india", "news", "today", "says", "under", "into", "over", "after", "about"]);
  const words = title.toLowerCase().match(/[a-z0-9-]{3,}/g) || [];
  const out = [];
  for (const w of [category.toLowerCase(), ...words]) {
    if (!stop.has(w) && !out.includes(w)) {
      out.push(w);
    }
  }
  return out.slice(0, 10);
}

async function fetchFeed(feedCfg) {
  const url = `https://news.google.com/rss/search?q=${encodeURIComponent(feedCfg.query)}&hl=en-IN&gl=IN&ceid=IN:en`;
  try {
    const res = await fetch(url, {
      headers: { "User-Agent": "CA-Pulse-Updater/2.0" }
    });
    if (!res.ok) {
      console.log(`[WARN] HTTP ${res.status} for ${feedCfg.category}`);
      return [];
    }
    const xml = await res.text();
    const itemMatches = xml.match(/<item>[\s\S]*?<\/item>/gi) || [];
    const results = [];

    for (const block of itemMatches.slice(0, ITEMS_PER_FEED)) {
      const rawTitle = extractTag(block, "title");
      const link = extractTag(block, "link");
      const pubDate = extractTag(block, "pubDate");
      const rawDesc = extractTag(block, "description");
      const sourceName = extractTag(block, "source") || "Regulatory News Feed";

      if (!rawTitle || !link) continue;

      const cleanTitle = rawTitle.replace(/\s+-\s+[^-]+$/, "").trim();
      const dateInfo = formatDateParts(pubDate);
      const summary = rawDesc.length > cleanTitle.length + 15
        ? rawDesc.slice(0, 360)
        : `${cleanTitle}. Published via ${sourceName} — verify full text on the official portal.`;

      const hash = crypto.createHash("sha1").update(normalizeKey(cleanTitle)).digest("hex").slice(0, 8).toUpperCase();
      const prefixMap = { "Income Tax": "IT", "GST": "GST", "MCA": "MCA", "CA Tech & ICAI": "TECH" };
      const prefix = prefixMap[feedCfg.category] || "AUTO";
      const nextYear = new Date().getUTCFullYear() + 1;
      const futureRegex = new RegExp(`\\b(upcoming|from april|w\\.e\\.f|effective from|extended till|${nextYear})\\b`, "i");
      const isFuture = futureRegex.test(`${cleanTitle} ${summary}`);

      results.push({
        id: `${prefix}-AUTO-${hash}`,
        category: feedCfg.category,
        timeline: isFuture ? "Future" : "Latest",
        title: cleanTitle,
        refNo: `Auto-Detected Alert (${sourceName})`,
        issueDate: dateInfo.iso,
        issueLabel: dateInfo.label,
        effectiveDate: dateInfo.iso,
        effectiveLabel: `Reported ${dateInfo.label} (Verify Official Circular)`,
        appliesTo: feedCfg.defaultAppliesTo,
        summary: summary,
        actionPoint: "Review the official circular/notification link and assess applicability for impacted client groups.",
        riskNote: "Confirm exact statutory effective date and penalty clauses from the primary government notification before advising clients.",
        sourceName: sourceName,
        sourceUrl: link,
        clientTypes: feedCfg.defaultClients,
        keywords: extractKeywords(cleanTitle, feedCfg.category)
      });
    }
    return results;
  } catch (err) {
    console.log(`[WARN] Failed ${feedCfg.category}: ${err.message}`);
    return [];
  }
}

async function main() {
  let existing = [];
  if (fs.existsSync(UPDATES_FILE)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(UPDATES_FILE, "utf8"));
      if (Array.isArray(parsed)) existing = parsed;
    } catch (err) {
      console.log(`[WARN] Could not parse updates.json: ${err.message}`);
    }
  }

  const seenIds = new Set(existing.map(x => x.id));
  const seenTitles = new Set(existing.map(x => normalizeKey(x.title)));
  const seenUrls = new Set(existing.map(x => String(x.sourceUrl || "").trim()));

  const newlyAdded = [];
  for (const cfg of RSS_FEEDS) {
    const items = await fetchFeed(cfg);
    for (const item of items) {
      const titleKey = normalizeKey(item.title);
      if (seenIds.has(item.id) || seenTitles.has(titleKey) || seenUrls.has(item.sourceUrl)) {
        continue;
      }
      seenIds.add(item.id);
      seenTitles.add(titleKey);
      seenUrls.add(item.sourceUrl);
      newlyAdded.push(item);
    }
  }

  if (newlyAdded.length === 0) {
    console.log("[INFO] No brand-new regulatory updates detected today.");
  }

  // Auto-age items older than 90 days into "Older" so the feed stays evergreen every year
  const ninetyDaysAgo = new Date(Date.now() - 90 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
  const combined = [...newlyAdded, ...existing]
    .map(item => {
      if (item.timeline === "Latest" && item.issueDate && item.issueDate < ninetyDaysAgo) {
        return { ...item, timeline: "Older" };
      }
      return item;
    })
    .sort((a, b) => String(b.issueDate || "").localeCompare(String(a.issueDate || "")))
    .slice(0, MAX_ITEMS);

  fs.writeFileSync(UPDATES_FILE, JSON.stringify(combined, null, 2) + "\n", "utf8");
  console.log(`[OK] Synced ${newlyAdded.length} new update(s). Total saved: ${combined.length}.`);
}

main();
