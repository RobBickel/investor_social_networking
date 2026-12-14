import { useEffect, useMemo, useRef, useState } from "react";
import { useLazyQuery, useMutation, useQuery } from "@apollo/client";
import ForceGraph2D from "react-force-graph-2d";
import { forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY } from "d3-force";
import { ASK, ENTITY, FILINGS, GRAPH, SEARCH, STATS } from "./queries";

const TYPE_COLOR: Record<string, string> = {
  fund: "#2f6db3", adviser: "#1d4f8c", company: "#b5651d", portfolio: "#c98a3e", person: "#4f8a5b",
  partner: "#4f8a5b", executive: "#6aa676", filing: "#8a8f98", law_firm: "#7b5ea7", bank: "#7b5ea7",
  hub: "#a14d6e", event: "#a14d6e", angel_network: "#7b5ea7", family_office: "#7b5ea7", private_credit: "#2f6db3",
};
const color = (t?: string) => TYPE_COLOR[t ?? ""] ?? "#6b7785";
const TYPE_LABEL: Record<string, string> = {
  fund: "Fund", adviser: "SEC adviser", company: "Company", portfolio: "Portfolio company", person: "Person",
  partner: "Fund partner", executive: "Executive", organization: "Organization", law_firm: "Law firm", bank: "Bank",
  hub: "Startup hub", event: "Event", angel_network: "Angel network", family_office: "Family office", private_credit: "Private credit",
};
const STATUS_LABEL: Record<string, string> = { operating: "Operating", acquired: "Acquired", rebranded: "Renamed", closed: "Closed", unclear: "Unverified" };
const SOURCE_LABEL: Record<string, string> = { curated: "Curated map only", sec: "SEC filings only", both: "Both" };
const sourceKind = (n: any) => {
  const c = n.sources?.includes("curated_map"), s = n.sources?.includes("sec_form_d");
  return c && s ? "both" : s ? "sec" : "curated";
};
const radius = (n: any) => 3 + Math.min(Math.sqrt(n.degree || 1), 7) * 1.5;  // capped so hubs don't swamp the view
export type Filters = { types: Set<string>; statuses: Set<string>; sources: Set<string> }; // hidden values
export type Evidence = { ids: string[]; label: string } | null;

type Turn = { q: string; a?: any; error?: string };

function Stats() {
  const { data } = useQuery(STATS, { pollInterval: 10000 });
  const s = data?.stats;
  if (!s) return null;
  const items: [string, number][] = [["entities", s.entities], ["facts", s.facts], ["relationships", s.relationships],
    ["raw records", s.rawRecords], ["SEC Form D", s.secFilings], ["queued", s.queued]];
  return <div className="stats">{items.map(([k, v]) => <div key={k}><b>{v.toLocaleString()}</b><span>{k}</span></div>)}</div>;
}

function Search({ onPick }: { onPick: (id: string) => void }) {
  const [text, setText] = useState("");
  const [run, { data }] = useLazyQuery(SEARCH);
  useEffect(() => { const t = setTimeout(() => text.trim().length > 1 && run({ variables: { text } }), 200); return () => clearTimeout(t); }, [text]);
  return (
    <div className="search">
      <input id="search" placeholder="Search companies, funds, people" value={text} onChange={(e) => setText(e.target.value)} />
      {text.length > 1 && data?.search?.length > 0 && (
        <ul>{data.search.map((e: any) => (
          <li key={e.id}><button onClick={() => { onPick(e.id); setText(""); }}>
            <i style={{ background: color(e.type) }} />{e.name}<small>{e.type}</small></button></li>))}</ul>)}
    </div>
  );
}

function EntityPanel({ id, onPick }: { id: string; onPick: (id: string) => void }) {
  const { data, loading } = useQuery(ENTITY, { variables: { id } });
  const e = data?.entity;
  if (loading && !e) return <section className="panel"><p className="muted">Loading…</p></section>;
  if (!e) return null;
  return (
    <section className="panel entity">
      <div className="eyebrow"><i style={{ background: color(e.type) }} />{e.type} · {e.sources.join(", ") || "graph only"}</div>
      <h2>{e.name}</h2>
      {e.attrs.length > 0 && <dl>{e.attrs.map((a: any) => <div key={a.key}><dt>{a.key.replace(/_/g, " ")}</dt>
        <dd>{/^https?:/.test(a.value) ? <a href={a.value} target="_blank" rel="noreferrer">{a.value.replace(/^https?:\/\//, "").slice(0, 40)}</a> : a.value}</dd></div>)}</dl>}
      <h3>Facts <span className="muted">{e.facts.length}</span></h3>
      <ul className="facts">{e.facts.map((f: any) => <li key={f.id}>{f.text}
        {f.url ? <a href={f.url} target="_blank" rel="noreferrer"> source</a> : <span className="nosrc"> no source</span>}</li>)}</ul>
      <h3>Connections <span className="muted">{e.neighbors.length}</span></h3>
      <ul className="links">{e.neighbors.map((n: any, i: number) => <li key={i}>
        <span className="rel">{n.direction === "out" ? "→" : "←"} {n.rel}</span>
        <button onClick={() => onPick(n.other.id)}><i style={{ background: color(n.other.type) }} />{n.other.name}</button></li>)}</ul>
    </section>
  );
}

function Filings({ onPick }: { onPick: (id: string) => void }) {
  const { data } = useQuery(FILINGS, { pollInterval: 30000 });
  if (!data?.filings?.length) return null;
  return (
    <section className="panel">
      <h3>Latest scraped Form D filings</h3>
      <ul className="filings">{data.filings.map((f: any) => <li key={f.accession}>
        <span className="mono">{f.filed}</span> <span className="tag">{f.form}</span>{" "}
        {f.issuer ? <button onClick={() => onPick(f.issuer.id)}>{f.issuer.name}</button> : <span className="muted">extracting…</span>}
        <a href={f.url} target="_blank" rel="noreferrer"> xml</a></li>)}</ul>
    </section>
  );
}

function Graph({ focus, evidence, filters, onPick, onClearEvidence, onData }: {
  focus: string | null; evidence: Evidence; filters: Filters; onPick: (id: string) => void;
  onClearEvidence: () => void; onData: (nodes: any[]) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const fg = useRef<any>(null);
  const [size, setSize] = useState({ w: 600, h: 500 });
  const [hover, setHover] = useState<any>(null);
  const vars = evidence ? { ids: evidence.ids } : { id: focus, hops: 1 };
  const { data, loading } = useQuery(GRAPH, { variables: vars });
  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: e.contentRect.height }));
    if (box.current) ro.observe(box.current);
    return () => ro.disconnect();
  }, []);

  // Lay the graph out before drawing it (like the published map): hubs repel strongly, leaves sit close to
  // their hub, and a weak pull to the centre keeps outliers in frame. The page opens already settled.
  const gd = useMemo(() => {
    if (!data) return { nodes: [], links: [] };
    const nodes = data.graph.nodes.map((n: any) => ({ ...n }));
    const links = data.graph.links.map((l: any) => ({ ...l }));
    const deg = new Map<string, number>();
    links.forEach((l: any) => { deg.set(l.source, (deg.get(l.source) ?? 0) + 1); deg.set(l.target, (deg.get(l.target) ?? 0) + 1); });
    nodes.forEach((n: any) => { n.leaf = (deg.get(n.id) ?? 0) <= 1; });
    const sim = forceSimulation(nodes)
      .force("link", forceLink(links).id((d: any) => d.id)
        .distance((l: any) => (l.source.leaf || l.target.leaf ? 14 : 34) + radius(l.source) + radius(l.target))
        .strength((l: any) => (l.source.leaf || l.target.leaf ? 0.9 : 0.5)))
      .force("charge", forceManyBody().strength((d: any) => (d.leaf ? -60 : -260)))
      .force("collide", forceCollide((d: any) => radius(d) + (d.leaf ? 2 : 5)))
      .force("x", forceX(0).strength(0.055))
      .force("y", forceY(0).strength(0.075))
      .stop();
    for (let i = 0; i < 400; i++) sim.tick();
    return { nodes, links };
  }, [data]);
  useEffect(() => { onData(gd.nodes); }, [gd]);
  useEffect(() => {
    if (!gd.nodes.length) return;
    const ev = evidence ? new Set(evidence.ids) : null;
    setTimeout(() => fg.current?.zoomToFit(400, ev ? 90 : 30, ev ? (n: any) => ev.has(n.id) : undefined), 60);
    setTimeout(() => { if ((fg.current?.zoom() ?? 0) > 3) fg.current?.zoom(3, 300); }, 520);  // a 2-node answer shouldn't fill the screen
  }, [gd, size.w, size.h]);

  const adj = useMemo(() => {
    const m = new Map<string, Set<string>>();
    gd.links.forEach((l: any) => {
      const a = l.source.id ?? l.source, b = l.target.id ?? l.target;
      (m.get(a) ?? m.set(a, new Set()).get(a)!).add(b);
      (m.get(b) ?? m.set(b, new Set()).get(b)!).add(a);
    });
    return m;
  }, [gd]);

  const hidden = (n: any) => filters.types.has(n.type) || (n.status && filters.statuses.has(n.status)) || filters.sources.has(sourceKind(n));
  // what is lit: hovered node + neighbours, else the answer's evidence, else the focused entity + neighbours
  const lit: Set<string> | null = useMemo(() => {
    const anchor = hover?.id ?? (evidence ? null : focus);
    if (anchor) return new Set([anchor, ...(adj.get(anchor) ?? [])]);
    if (evidence) return new Set(evidence.ids);
    return null;
  }, [hover, focus, evidence, adj]);
  const core = hover?.id ?? (evidence ? null : focus);
  const touches = (l: any) => {
    const a = l.source.id, b = l.target.id;
    if (core) return a === core || b === core;
    if (evidence) return evidence.ids.includes(a) && evidence.ids.includes(b) || (lit?.has(a) && lit?.has(b));
    return false;
  };
  const dark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  const ink = dark ? "#dfe6ee" : "#1b2530", bg = dark ? "#11161c" : "#f3f5f7";

  return (
    <div className="graph" ref={box} onMouseLeave={() => setHover(null)}>
      <ForceGraph2D ref={fg} graphData={gd} width={size.w} height={size.h} backgroundColor="rgba(0,0,0,0)"
        warmupTicks={0} cooldownTicks={0} enableNodeDrag={true}
        nodeVisibility={(n: any) => !hidden(n)}
        linkVisibility={(l: any) => !hidden(l.source) && !hidden(l.target)}
        nodeLabel={(n: any) => `${n.name} · ${TYPE_LABEL[n.type] ?? n.type}${n.status ? " · " + (STATUS_LABEL[n.status] ?? n.status) : ""} · ${SOURCE_LABEL[sourceKind(n)]}`}
        onNodeHover={(n: any) => setHover(n)}
        onNodeClick={(n: any) => onPick(n.id)}
        onNodeDragEnd={(n: any) => { n.fx = n.x; n.fy = n.y; }}
        linkColor={(l: any) => touches(l) ? (dark ? "rgba(127,176,221,0.9)" : "rgba(31,78,121,0.85)")
          : lit ? (dark ? "rgba(200,210,220,0.05)" : "rgba(40,50,60,0.05)") : (dark ? "rgba(200,210,220,0.22)" : "rgba(40,50,60,0.2)")}
        linkWidth={(l: any) => (touches(l) ? 1.6 : 0.6)}
        linkDirectionalArrowLength={(l: any) => (touches(l) ? 3.5 : 0)} linkDirectionalArrowRelPos={1}
        linkCanvasObjectMode={() => "after"}
        linkCanvasObject={(l: any, ctx, scale) => {
          if (!touches(l) || !lit || lit.size > 40) return;  // label relationships only around the lit node
          const x = (l.source.x + l.target.x) / 2, y = (l.source.y + l.target.y) / 2;
          const t = String(l.rel).replace(/^portfolio · /, "portfolio: ").slice(0, 38);
          ctx.font = `${9 / scale}px IBM Plex Mono, monospace`;
          const w = ctx.measureText(t).width;
          ctx.fillStyle = bg; ctx.globalAlpha = 0.85; ctx.fillRect(x - w / 2 - 2 / scale, y - 6 / scale, w + 4 / scale, 9 / scale);
          ctx.globalAlpha = 1; ctx.fillStyle = dark ? "#9fc3e6" : "#1f4e79"; ctx.textAlign = "center"; ctx.fillText(t, x, y + 1 / scale);
        }}
        nodeCanvasObjectMode={() => "replace"}
        nodePointerAreaPaint={(n: any, c, ctx) => { ctx.fillStyle = c; ctx.beginPath(); ctx.arc(n.x, n.y, radius(n) + 2, 0, 2 * Math.PI); ctx.fill(); }}
        nodeCanvasObject={(n: any, ctx, scale) => {
          const r = radius(n), on = !lit || lit.has(n.id), src = sourceKind(n);
          ctx.globalAlpha = (on ? 1 : 0.12) * (n.flag === "former" ? 0.45 : 1);
          ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, 2 * Math.PI);
          if (src === "sec") { ctx.fillStyle = bg; ctx.fill(); ctx.lineWidth = 1.6 / scale; ctx.strokeStyle = color(n.type); ctx.stroke(); }
          else { ctx.fillStyle = color(n.type); ctx.fill(); }
          if (src === "both") { ctx.beginPath(); ctx.arc(n.x, n.y, r + 1.6, 0, 2 * Math.PI); ctx.lineWidth = 0.9 / scale; ctx.strokeStyle = color(n.type); ctx.stroke(); }
          if (n.flag === "verify") {  // dated or disputed: dashed ring, as on the published map
            ctx.setLineDash([2, 1.5]); ctx.beginPath(); ctx.arc(n.x, n.y, r + 3, 0, 2 * Math.PI);
            ctx.lineWidth = 1.2 / scale; ctx.strokeStyle = dark ? "#e39a5c" : "#a3561c"; ctx.stroke(); ctx.setLineDash([]);
          }
          if (n.id === focus || evidence?.ids.includes(n.id)) {
            ctx.beginPath(); ctx.arc(n.x, n.y, r + 4.5, 0, 2 * Math.PI); ctx.lineWidth = 1.8 / scale; ctx.strokeStyle = ink; ctx.stroke();
          }
          const showLabel = on && (n.id === hover?.id || n.id === focus || evidence?.ids.includes(n.id) || (lit && lit.size <= 30) || n.degree >= 8 || scale > 2.2);
          if (showLabel) {
            ctx.font = `${n.id === focus || n.id === hover?.id ? 600 : 400} ${11 / scale}px IBM Plex Sans, sans-serif`;
            ctx.fillStyle = ink; ctx.textAlign = "left"; ctx.fillText(n.name ?? n.id, n.x + r + 3, n.y + 3.5 / scale);
          }
          ctx.globalAlpha = 1;
        }} />
      {evidence && <div className="evidence-bar"><span>Evidence: {evidence.label}</span><button onClick={onClearEvidence}>Clear</button></div>}
      <div className="graph-caption">{loading ? "Loading…" : evidence ? "Answer evidence and its connections" : focus ? "1-hop neighbourhood · hover to trace · click to move" : "Best-connected entities · hover to trace · click for details"}</div>
    </div>
  );
}

function Legend({ nodes, filters, setFilters }: { nodes: any[]; filters: Filters; setFilters: (f: Filters) => void }) {
  const count = (f: (n: any) => boolean) => nodes.filter(f).length;
  const types = Object.keys(TYPE_LABEL).filter((t) => count((n) => n.type === t) > 0);
  const statuses = Object.keys(STATUS_LABEL).filter((s) => count((n) => n.status === s) > 0);
  const toggle = (k: keyof Filters, v: string) => {
    const next = new Set(filters[k]); next.has(v) ? next.delete(v) : next.add(v);
    setFilters({ ...filters, [k]: next });
  };
  const any = filters.types.size + filters.statuses.size + filters.sources.size > 0;
  return (
    <section className="panel legend">
      <div className="legend-head"><h3>Entity types</h3>
        {any && <button onClick={() => setFilters({ types: new Set(), statuses: new Set(), sources: new Set() })}>Show all</button>}</div>
      <div className="chipset">{types.map((t) => <button key={t} className="chip" aria-pressed={!filters.types.has(t)} onClick={() => toggle("types", t)}>
        <i style={{ background: color(t) }} />{TYPE_LABEL[t]} <span>{count((n) => n.type === t)}</span></button>)}</div>
      {statuses.length > 0 && <><h3>Portfolio status</h3>
        <div className="chipset">{statuses.map((s) => <button key={s} className="chip" aria-pressed={!filters.statuses.has(s)} onClick={() => toggle("statuses", s)}>
          {STATUS_LABEL[s]} <span>{count((n) => n.status === s)}</span></button>)}</div></>}
      <h3>Source</h3>
      <div className="chipset">{(["both", "curated", "sec"] as const).map((k) => <button key={k} className="chip" aria-pressed={!filters.sources.has(k)} onClick={() => toggle("sources", k)}>
        <svg width="16" height="12" aria-hidden="true"><circle cx="8" cy="6" r={k === "both" ? 3.2 : 4} fill={k === "sec" ? "none" : "currentColor"} stroke="currentColor" strokeWidth="1.3" />
          {k === "both" && <circle cx="8" cy="6" r="5.4" fill="none" stroke="currentColor" strokeWidth="0.8" />}</svg>
        {SOURCE_LABEL[k]} <span>{count((n) => sourceKind(n) === k)}</span></button>)}</div>
      <p className="legend-note"><svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5.5" fill="none" stroke="var(--warn)" strokeDasharray="2 1.5" /></svg>
        Dashed ring: title is dated or sources disagree. Faded: former role. Hollow: found only in SEC filings, not yet reviewed.</p>
    </section>
  );
}

function Chat({ onPick, onEvidence }: { onPick: (id: string) => void; onEvidence: (e: Evidence) => void }) {
  const [q, setQ] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [ask, { loading }] = useMutation(ASK);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); }, [turns]); // block body: scrollIntoView can return a Promise
  const submit = async (question: string) => {
    if (!question.trim() || loading) return;
    setQ(""); setTurns((t) => [...t, { q: question }]);
    try {
      const { data } = await ask({ variables: { q: question } });
      setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, a: data.ask } : x)));
    } catch (e: any) { setTurns((t) => t.map((x, i) => (i === t.length - 1 ? { ...x, error: e.message } : x))); }
  };
  const examples = ["Which funds does SixThirty manage and what are they worth?",
    "Compare Cultivation Capital and Lewis & Clark Partners by assets.", "Who are the directors of Immunophotonics?"];
  return (
    <section className="chat">
      <header><h2>Ask the map</h2><p className="muted">Qwen3-4B on Docker Model Runner (Metal GPU) · every kept sentence cites a source fact</p></header>
      <div className="turns">
        {turns.length === 0 && <div className="examples">{examples.map((x) => <button key={x} onClick={() => submit(x)}>{x}</button>)}</div>}
        {turns.map((t, i) => <div key={i} className="turn">
          <p className="q">{t.q}</p>
          {!t.a && !t.error && <p className="muted">Retrieving from Neo4j and drafting…</p>}
          {t.error && <p className="err">{t.error}</p>}
          {t.a && <Answer a={t.a} onPick={onPick} onEvidence={onEvidence} />}
        </div>)}
        <div ref={end} />
      </div>
      <form onSubmit={(e) => { e.preventDefault(); submit(q); }}>
        <input id="question" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about funds, filings, people…" />
        <button disabled={loading}>{loading ? "…" : "Ask"}</button>
      </form>
    </section>
  );
}

function Answer({ a, onPick, onEvidence }: { a: any; onPick: (id: string) => void; onEvidence: (e: Evidence) => void }) {
  const src = Object.fromEntries(a.sources.map((s: any) => [s.id, s]));
  const show = (ids: string[], label: string) => ids.length && onEvidence({ ids, label });
  const allIds = [...new Set(a.sources.flatMap((s: any) => s.entityIds))] as string[];
  return (
    <div className={`answer ${a.abstained ? "abstained" : ""}`}>
      {a.answer.split("\n").map((line: string, i: number) => <p key={i}>{line.split(/(\[F\d+\])/).map((part, j) => {
        if (!/^\[F\d+\]$/.test(part)) return part;
        const s = src[part.slice(1, -1)];
        return <button key={j} className="cite" title={`${s?.text ?? ""}\n\nClick to show on the graph`}
          onClick={() => s && show(s.entityIds, `${s.id} · ${s.text.slice(0, 90)}${s.text.length > 90 ? "…" : ""}`)}>{part.slice(1, -1)}</button>;
      })}</p>)}
      {!a.abstained && allIds.length > 0 && <button className="show-evidence" onClick={() => show(allIds, `all ${a.sources.length} cited facts`)}>Show all evidence on the graph</button>}
      {a.entities.length > 0 && <div className="chips">{a.entities.map((e: any) =>
        <button key={e.id} onClick={() => onPick(e.id)}><i style={{ background: color(e.type) }} />{e.name}</button>)}</div>}
      {a.removed.length > 0 && <details><summary>Verifier removed {a.removed.length} sentence{a.removed.length > 1 ? "s" : ""}</summary>
        <ul>{a.removed.map((r: any, i: number) => <li key={i}>{r.text} <em>({r.problems.join("; ")})</em></li>)}</ul></details>}
      <details><summary>Sources ({a.sources.length}) · {a.seconds}s</summary>
        <ul className="srcs">{a.sources.map((s: any) => <li key={s.id}><b>{s.id}</b> {s.text}
          {s.url && <a href={s.url} target="_blank" rel="noreferrer"> source</a>}</li>)}</ul></details>
    </div>
  );
}

export default function App() {
  const [focus, setFocusRaw] = useState<string | null>(null);
  const [evidence, setEvidence] = useState<Evidence>(null);
  const [filters, setFilters] = useState<Filters>({ types: new Set(), statuses: new Set(), sources: new Set() });
  const [graphNodes, setGraphNodes] = useState<any[]>([]);
  const setFocus = (id: string | null) => { setEvidence(null); setFocusRaw(id); };
  const top = [...graphNodes].sort((a, b) => b.degree - a.degree).slice(0, 8);
  return (
    <div className="app">
      <header className="top">
        <h1>STL VC Graph</h1>
        <span className="muted">SEC Form D → Cassandra → extraction → Neo4j → GraphQL · small-model RAG</span>
        <Stats />
      </header>
      <aside className="left">
        <Search onPick={setFocus} />
        {focus ? <EntityPanel id={focus} onPick={setFocus} /> : (
          <section className="panel">
            <h3>Most connected in view</h3>
            <ul className="links">{top.map((n) => <li key={n.id}><button onClick={() => setFocus(n.id)}>
              <i style={{ background: color(n.type) }} />{n.name}</button><span className="rel">{n.degree} connections · {TYPE_LABEL[n.type] ?? n.type}</span></li>)}</ul>
          </section>)}
        {focus && <button className="reset" onClick={() => setFocus(null)}>Back to overview</button>}
        <Legend nodes={graphNodes} filters={filters} setFilters={setFilters} />
        {!focus && <Filings onPick={setFocus} />}
      </aside>
      <main><Graph focus={focus} evidence={evidence} filters={filters} onPick={setFocus}
        onClearEvidence={() => setEvidence(null)} onData={setGraphNodes} /></main>
      <Chat onPick={setFocus} onEvidence={setEvidence} />
    </div>
  );
}
