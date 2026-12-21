"""Spans métier minimaux. Aucun jeton, en-tête ou texte envoyé à la télémétrie."""

from contextlib import contextmanager


@contextmanager
def stage(role, kind, turn):
    import mlflow

    with mlflow.start_span(
        name=f"{kind}.{role}",
        span_type={"tools": "TOOL", "models": "LLM", "role": "AGENT"}.get(kind, "CHAIN"),
    ) as span:
        span.set_inputs({"turn": turn})
        yield span


async def measured(run, body, space):
    import mlflow

    with mlflow.start_span(name="nba.v3", span_type="CHAIN") as span:
        span.set_inputs({"run": body.run, "dataset": body.dataset, "date": body.date})
        result = await run("v3", body.run, location="Databricks Apps", space=space, observer=stage)
        span.set_outputs(
            {k: result[k] for k in ("trace", "method", "exact", "status", "mcp", "elapsed_ms")}
        )
        result["mlflow_trace"] = span.trace_id
    return result
