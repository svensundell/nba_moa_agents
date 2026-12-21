"""Routage explicite en français. La session ne survit pas à la conversation."""

import asyncio

from agent_framework import AgentResponse, BaseAgent, Message, ResponseStream

from .domain import DATA, Claim, validate


class StatsAgent(BaseAgent):
    def __init__(self, rt):
        super().__init__(name="stats", description="Analyse du dernier match NBA")
        self.rt = rt

    def run(self, messages, *, stream=False, context=None, **kwargs):
        async def answer():
            if context is not None:
                (team, series, day), refs = context
                if (team, series, day) != ("OKC", DATA["series"], self.rt.req.day):
                    raise PermissionError
                text = f"{team} · {series} : seul le match du {day} est couvert {refs}."
                if "manque" in messages.casefold():
                    text += " Il manque les feuilles des matches 1 à 6."
                else:
                    text += " Les six autres feuilles manquent pour le bilan."
                return AgentResponse(messages=[Message("assistant", [text])])
            claim = await self.specialist(messages)
            return AgentResponse(messages=[Message("assistant", [claim.model_dump_json()])])

        async def updates():
            for update in (await answer()).to_updates():
                yield update

        if stream:
            return ResponseStream(updates(), finalizer=AgentResponse.from_updates)
        return answer()

    async def specialist(self, question):
        name = await self.rt.complete(
            "select", {"question": question, "tools": ["nba_scoreboard", "nba_boxscore"]}
        )
        if name not in ("nba_scoreboard", "nba_boxscore"):
            raise PermissionError
        score = await self.rt.collect("scores")
        if score.status != "ok":
            raise ValueError("Score absent")
        if name == "nba_boxscore":
            stats = await self.rt.collect("stats")
            if stats.status != "ok" or score.facts != stats.facts:
                raise ValueError("Feuille non confirmée")
            return Claim(
                role="stats",
                text=f"Total OKC sur la feuille : {stats.facts['OKC']}.",
                refs=[1, 3],
                turn=0,
            )
        win, lose = sorted(score.facts, key=score.facts.get, reverse=True)
        return Claim(
            role="stats",
            text=f"{win} devance {lose} de {score.facts[win] - score.facts[lose]} points.",
            refs=[1],
            turn=0,
        )


class Conversation:
    def __init__(self, rt, draft):
        validate(draft, rt.req.day)
        self.rt = rt
        self.owner = rt.req.owner_id
        self.active = "principal"
        self.filters = ("OKC", DATA["series"], rt.req.day)
        self.refs = draft.claims[0].refs
        self.transfers = 0
        self.stats = StatsAgent(rt)

    def transfer(self, to):
        if self.transfers >= 2:
            raise PermissionError("Deux transferts maximum")
        self.transfers += 1
        self.active = to
        self.rt.event(to, "start", "Transfert de conversation")

    async def ask(self, actor, question, allowed=True):
        if actor != self.owner or not allowed or self.rt.denied:
            raise PermissionError
        q = question.casefold()
        if q in ("retour", "fin"):
            if self.active != "principal":
                self.transfer("principal")
            return "Retour au principal."
        if "série" in q and self.active == "principal":
            self.transfer("stats")
        if self.active == "stats":
            with self.rt.span("stats", "handoff"):
                answer = await self.stats.run(question, context=(self.filters, self.refs))
                return answer.text
        if "écart" not in q and "feuille" not in q:
            return "Voulez-vous l’écart du dernier match ou le bilan de la série ?"

        stats = self.stats.as_tool(arg_name="question")

        async def call():
            (content,) = await stats.invoke(arguments={"question": question})
            return Claim.model_validate_json(content.text)

        async with asyncio.timeout(self.rt.req.budget.seconds):
            answer = await self.rt.invoke("stats_tool", "tools", call)
        self.refs = answer.refs
        return f"Résumé du principal · {answer.text} {answer.refs}"
