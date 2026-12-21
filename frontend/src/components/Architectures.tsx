import { useEffect, useRef, useState } from "react";
import type { LanguageCode } from "../api";
import "./architectures.css";

const versions = ["v1", "v2", "v3"] as const;
type Version = typeof versions[number];
const archives = {
  app: {version:"v2",run:"6f12cc5aaab24fd08a3828e9dce99617",label:"App Service + Toolbox"},
  hosted: {version:"v2",run:"a4f7470ddf0a4747af2219d9632b2400",label:"Foundry Hosted Agent"},
  gold: {version:"v3",run:"2c4d9d25de934f97abd3403560672002",label:"Genie + Delta Gold"},
} as const;
type Mode = "offline" | "online" | "replay" | keyof typeof archives;
function isArchive(mode: Mode): mode is keyof typeof archives {
  return Object.prototype.hasOwnProperty.call(archives, mode);
}
const names = { v1: "LangGraph", v2: "Microsoft Agent Framework", v3: "Azure Databricks" };
const stack = { v1: "OpenRouter", v2: "Foundry", v3: "MAF · SQL / Genie" };
type Span = { role: string; kind: string; start_ms: number; end_ms: number; status: string; tool?: string };
type Result = {
  version: Version; trace: string; run: string; dataset: string; date: string; status: string;
  method: string; review?: string; mlflow_trace?: string; model: string; location: string; text: string; exact: boolean;
  elapsed_ms: number; round_trip_ms?: number; tokens: number | null; input_tokens: number | null; output_tokens: number | null;
  cost: number | null; currency: string | null; mcp: number; spans: Span[];
  evidence: { id: number; tool: string; role: string; facts: Record<string,number>; url: string | null; status: string }[];
};
type Outcome = { data?: Result; error?: string; wall?: number };
const corpus = "e489def63cafecf4e42a8a3f811744fd6ac3a054660052f2fb8c17614bce611c";

export function Architectures({ language }: { language: LanguageCode }) {
  const fr = language === "fr";
  const [selected, select] = useState<Version | "all">("all");
  const [mode, setMode] = useState<Mode>("replay");
  const [available, setAvailable] = useState<Mode>("replay");
  const [results, setResults] = useState<Partial<Record<Version, Outcome>>>({});
  const [busy, setBusy] = useState(false);
  const started = useRef(false);
  const current = useRef<AbortController>();
  const recorded = mode === "replay" || isArchive(mode);
  const options = (Object.keys(archives) as (keyof typeof archives)[]).filter(k => archives[k].version === selected);
  const shown = selected === "all" ? versions : [selected];
  useEffect(() => {
    const controller = new AbortController();
    const ticket = location.hash.startsWith("#lab=") ? location.hash.slice(5) : "";
    if (ticket) history.replaceState(null,"",location.pathname + location.search);
    fetch("/api/architectures/session", ticket ? {method:"POST", headers:{"X-NBA-Ticket":ticket}} : {signal:controller.signal}).then(r => r.ok ? r.json() : null).then(info => {
      if (info?.mode === "offline" || info?.mode === "online") {
        setAvailable(info.mode);
        if (!started.current) setMode(info.mode);
      }
    }).catch(() => {});
    return () => { controller.abort(); current.current?.abort(); };
  }, []);

  async function launch() {
    if (busy) return;
    started.current = true;
    setBusy(true);
    setResults({});
    const control = new AbortController();
    current.current = control;
    const run = crypto.randomUUID().replaceAll("-", "");
    const timer = window.setTimeout(() => control.abort(), 105000);
    await Promise.allSettled(shown.map(async version => {
      const start = performance.now();
      let outcome: Outcome;
      try {
        const r = isArchive(mode)
          ? await fetch(`/examples/cloud-20261219-${mode}.json`, {signal:control.signal})
          : mode === "replay"
          ? await fetch(`/examples/cloud-20261218-${version}.json`, {signal:control.signal})
          : await fetch(`/api/architectures/${version}`, {
              method:"POST", headers:{"Content-Type":"application/json","X-NBA-Lab":"1"},
              body:JSON.stringify({run, date:"2025-06-22", dataset:"finals-v1"}), signal:control.signal,
            });
        if (!r.ok) throw new Error(String(r.status));
        const data = await r.json() as Result;
        if (data.version !== version || data.dataset !== corpus || data.date !== "2025-06-22" ||
            (data.run !== (isArchive(mode) ? archives[mode].run : mode === "replay" ? "a5b55be8a717427289617bcc313a2d50" : run)) || !Array.isArray(data.spans) || !Array.isArray(data.evidence)) throw new Error("contract");
        outcome = {data, wall: recorded ? data.round_trip_ms : performance.now()-start};
      } catch (error) {
        const code = error instanceof Error ? error.message : "";
        outcome = {error: code === "429" ? (fr ? "Quota atteint" : "Quota reached")
          : code === "403" ? (fr ? "Accès refusé" : "Access denied")
          : code === "contract" ? (fr ? "Lot incompatible" : "Dataset mismatch")
          : (fr ? "Service indisponible" : "Service unavailable")};
      }
      setResults(prev => ({...prev,[version]:outcome}));
    }));
    window.clearTimeout(timer);
    setBusy(false);
  }
  return <section className="bench">
    <div className="bench-head">
      <small>{fr ? "Finales NBA" : "NBA Finals"} &nbsp; / &nbsp; 22.06.2025 &nbsp; / &nbsp; OKC – IND</small>
      <h1>{fr ? "Comparer les architectures" : "Compare architectures"}</h1>
      <p>{fr ? "Brief du 23 juin · Qui a gagné hier, de combien, et sur quelles sources ?" : "June 23 brief · Who won yesterday, by how much, and according to which sources?"}</p>
    </div>
    <div className="bench-controls">
      <label>Architecture<select disabled={busy} value={selected} onChange={e => {started.current=true;if(isArchive(mode)) setMode("replay");select(e.target.value as Version | "all");setResults({});}}>
        <option value="all">{fr ? "Les trois en parallèle" : "All three in parallel"}</option>
        {versions.map(v => <option key={v} value={v}>{v.toUpperCase()} · {names[v]}</option>)}
      </select></label>
      <label>{fr ? "Exécution" : "Execution"}<select value={mode} disabled={busy || (available==="replay" && !options.length)} onChange={e => {started.current=true;setMode(e.target.value as Mode);setResults({});}}>
        {available==="offline" && <option value="offline">{fr ? "Locale · sans réseau" : "Local · offline"}</option>}
        {available==="online" && <option value="online">{fr ? "En ligne · privé" : "Online · private"}</option>}
        <option value="replay">{fr ? "Replay cloud · 18/12/2026" : "Cloud replay · Dec 18, 2026"}</option>
        {options.map(k => <option key={k} value={k}>Replay 19/12 · {archives[k].label}</option>)}
      </select></label>
      <button className="btn" disabled={busy} onClick={() => void launch()}>{busy ? "…" :
        recorded ? (fr ? "Voir le replay" : "Show replay") :
        selected==="all" ? (fr ? "Comparer" : "Compare") : (fr ? "Exécuter" : "Run")}</button>
    </div>
    <p className="bench-note">{fr ? "Lot fixe finals-v1 · Français · " : "Fixed finals-v1 dataset · French · "}
      {isArchive(mode) ? (fr ? "Essai individuel du 19 décembre 2026. Aucun nouvel appel. " : "Individual test recorded December 19, 2026. No new calls. ") +
        (mode==="gold" ? (fr ? "Genie via API REST, vue Gold. Trace détaillée archivée séparément." : "Genie REST API, Gold view. Detailed trace archived separately.") :
         mode==="hosted" ? (fr ? "Graphe hébergé dans Foundry. Durée interne hors démarrage." : "Foundry-hosted graph. Runtime excludes cold start.") :
         (fr ? "Graphe sur App Service, Toolbox et Prompt Agent." : "App Service graph, Toolbox and Prompt Agent.")) :
      mode==="replay" ? (fr ? "Exécution enregistrée le 18 décembre 2026. Aucun nouvel appel aux fournisseurs. Jetons et prix de Genie non communiqués." : "Recorded on December 18, 2026. No new provider calls. Genie tokens and pricing unavailable.") :
      mode==="online" ? (fr ? "Relecture distante pour V1 et V2. Calcul statistique pour V3." : "Remote review for V1 and V2. Statistical computation for V3.") :
      (fr ? "Données de test et relecture simulée. Aucun appel cloud." : "Fixture data and simulated review. No cloud calls.")}</p>
    <div className="bench-grid" aria-live="polite">
      {shown.map(v => <article key={v} data-version={v}>
        <header><span>{v.toUpperCase()}</span><div><h2>{names[v]}</h2><p>{stack[v]}</p></div></header>
        {results[v]?.data ? <Score data={results[v]!.data!} fr={fr} mode={mode} wall={results[v]?.wall} /> :
          <p className="bench-empty" role="status">{results[v]?.error || (busy ? (fr?"En cours…":"Running…") :
          (fr?"En attente du lancement":"Ready to run"))}</p>}
      </article>)}
    </div>
    <p className="bench-note">{fr ? "Les temps du graphe incluent la collecte et la relecture. Le coût affiché couvre l’inférence, hors hébergement. Le brief V1 habituel reste disponible dans Brief multi-agent." : "Run times include data collection and review. Inference costs exclude hosting. The regular V1 brief remains available in Multi-agent brief."}</p>
  </section>;
}

function Score({data:d,fr,mode,wall}:{data:Result;fr:boolean;mode:Mode;wall?:number}) {
  const total = Math.max(1,...d.spans.map(s => s.end_ms));
  const price = d.cost == null ? "—" : d.cost.toLocaleString(fr ? "fr-FR":"en-US",{maximumFractionDigits:8}) + " " + d.currency;
  const rows = [
    [fr?"Durée du parcours":"Run time",d.elapsed_ms.toFixed(1)+" ms"],
    ...(wall ? [[fr?"Aller-retour":"Round trip",Math.round(wall)+" ms"]] : []),
    [fr?"Jetons":"Tokens", d.tokens ?? "—"],[fr?"Coût estimé":"Est. cost",price],
    [fr?"Appels MCP":"MCP calls",d.mcp],
  ];
  return <>
    <div className="bench-body">
      <div className="bench-source">{(mode==="replay" || isArchive(mode))?"Replay · ":""}{d.location} · {d.method}</div>
      {d.review?.startsWith("service/") && <div className="bench-source">Foundry Agent Service · {d.review.slice(8)}</div>}
      {d.mlflow_trace && <div className="bench-source">MLflow · {fr?"Identifiant émis":"Trace ID issued"}</div>}
      <div className="bench-model">{d.model.startsWith("service/nba-referee@") ? "GPT-4.1 mini · nba-review" : d.model==="simulated" ? (fr?"Relecteur simulé":"Simulated review") : (d.model==="model/nba-review" ? "GPT-4.1 mini · nba-review" : d.model)}</div>
      <b className={d.exact?"bench-ok":"bench-warn"}>{d.exact ? (fr?"✓ Score, écart et citations vérifiés":"✓ Score, margin and citations verified") : d.status}</b>
      <p className="bench-answer">{d.text}</p>
      <dl>{rows.map(([key,value])=><div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
      <details><summary>{fr?"Preuves":"Evidence"} · {d.evidence.length}</summary>
        {d.evidence.map(e=><p className="bench-proof" key={e.id}>[{e.id}] {e.role} · {e.tool}<br/>
        {Object.entries(e.facts).map(([k,v])=>k+" "+v).join(" · ") || e.status} {e.url && <a className="text-link" href={e.url} rel="noreferrer" target="_blank">ESPN ↗</a>}</p>)}
      </details>
      <details><summary>{fr?"Déroulé et trace":"Timeline and trace"}</summary>
        {d.spans.map((s,i)=><div className="bench-span" key={i}>
          <div>{s.tool || s.role} · {s.status} <span>{(s.end_ms-s.start_ms).toFixed(2)} ms</span></div>
          <div><i style={{left:100*s.start_ms/total+"%",width:100*(s.end_ms-s.start_ms)/total+"%"}}/></div>
        </div>)}
        <code>Trace {d.trace}<br/>Run {d.run}{d.mlflow_trace && <><br/>MLflow {d.mlflow_trace}</>}<br/>SHA-256 {d.dataset}</code>
        <a className="text-link" download={d.version+"-"+d.trace+".json"} href={"data:application/json;charset=utf-8,"+encodeURIComponent(JSON.stringify(d,null,2))}>JSON ↓</a>
      </details>
    </div>
  </>;
}
