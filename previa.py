"""Bancada: sonda das fontes de placar saindo do Railway (02/12/2026).

A ESPN recusa o apurador desde 02/12 14h42 (HTTP 403). Aqui só se pergunta,
com o mesmo cartão de visita do apurador, se a NBA (os arquivos abertos do
nba.com) e a NHL (a API aberta da liga) respondem saindo deste servidor.
Só lê (GET) e escreve no log: não manda nada no Telegram nem grava nada.
"""
import os, sys, time
from datetime import datetime, timedelta, timezone

for k in list(os.environ):
    if k.startswith('TELEGRAM') or k in ('SUPABASE_KEY', 'ANTHROPIC_KEY'):
        os.environ.pop(k, None)

import requests

S = requests.Session()
S.headers['User-Agent'] = 'rm-apurador-piloto/0.1 (python-requests)'


def get(nome, url):
    t = time.time()
    try:
        r = S.get(url, timeout=30)
    except Exception as e:
        print(f'S| {nome}: ERRO {type(e).__name__}: {e}', flush=True)
        return None
    ms = int((time.time() - t) * 1000)
    print(f'S| {nome}: HTTP {r.status_code} | {len(r.content)} bytes | {ms} ms | '
          f'{r.headers.get("content-type", "")} | {r.headers.get("server", "")}', flush=True)
    if r.status_code != 200:
        print(f'S| {nome}: corpo {r.text[:200]!r}', flush=True)
        return None
    try:
        return r.json()
    except Exception:
        print(f'S| {nome}: não é JSON: {r.text[:200]!r}', flush=True)
        return None


agora = datetime.now(timezone.utc)
hoje = (agora - timedelta(hours=8)).strftime('%Y%m%d')
print(f'S| início {agora.isoformat()}', flush=True)

# 1) A ESPN, pra comparar
get('espn nba', f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={hoje}')

# 2) NBA: o placar do dia
sb = get('nba placar do dia', 'https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json')
hoje_ids = []
if sb:
    s = sb.get('scoreboard') or {}
    jogos = s.get('games') or []
    print(f'S| nba placar do dia: gameDate {s.get("gameDate")} | {len(jogos)} jogos', flush=True)
    for g in jogos:
        h, a = g.get('homeTeam') or {}, g.get('awayTeam') or {}
        hoje_ids.append(g.get('gameId'))
        print(f'S|   {g.get("gameId")} st={g.get("gameStatus")} {g.get("gameStatusText")!r} {g.get("gameTimeUTC")} '
              f'{a.get("teamCity")} {a.get("teamName")} ({a.get("teamTricode")}) {a.get("score")} x '
              f'{h.get("score")} {h.get("teamCity")} {h.get("teamName")} ({h.get("teamTricode")})', flush=True)

# 3) NBA: o calendário da temporada (pra achar um jogo já terminado)
cal = get('nba calendário', 'https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json')
ontem_id = None
if cal:
    datas = (cal.get('leagueSchedule') or {}).get('gameDates') or []
    print(f'S| nba calendário: {len(datas)} datas', flush=True)
    terminados = []
    for d in datas:
        for g in d.get('games') or []:
            if g.get('gameStatus') == 3:
                terminados.append((g.get('gameDateTimeUTC') or g.get('gameDateEst') or '', g.get('gameId')))
    terminados.sort()
    if terminados:
        ontem_id = terminados[-1][1]
        print(f'S| nba calendário: {len(terminados)} jogos terminados, o último {terminados[-1]}', flush=True)
        exemplo = next((g for d in datas for g in d.get('games') or [] if g.get('gameId') == ontem_id), {})
        print(f'S| nba calendário: campos de um jogo {sorted(exemplo.keys())[:40]}', flush=True)

# 4) NBA: o boxscore de um jogo terminado e o de um jogo de hoje (antes de começar)
for nome, gid in (('nba boxscore terminado', ontem_id), ('nba boxscore de hoje', hoje_ids[0] if hoje_ids else None)):
    if not gid:
        continue
    bx = get(nome, f'https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{gid}.json')
    if bx:
        g = bx.get('game') or {}
        h, a = g.get('homeTeam') or {}, g.get('awayTeam') or {}
        print(f'S| {nome}: {gid} st={g.get("gameStatus")} {g.get("gameStatusText")!r} '
              f'{a.get("teamTricode")} {a.get("score")} x {h.get("score")} {h.get("teamTricode")} | '
              f'jogadores {len(a.get("players") or [])}+{len(h.get("players") or [])}', flush=True)
        p = next(iter(h.get('players') or []), None)
        if p:
            st = p.get('statistics') or {}
            print(f'S| {nome}: campos do jogador {sorted(p.keys())}', flush=True)
            print(f'S| {nome}: estatísticas {sorted(st.keys())}', flush=True)
            print(f'S| {nome}: exemplo {p.get("name")} pts {st.get("points")} reb {st.get("reboundsTotal")} '
                  f'ast {st.get("assists")} 3pm {st.get("threePointersMade")} stl {st.get("steals")} blk {st.get("blocks")}', flush=True)

# 5) NHL: o placar de ontem e um boxscore
ontem = (agora - timedelta(hours=8) - timedelta(days=1)).strftime('%Y-%m-%d')
nhl = get('nhl placar', f'https://api-web.nhle.com/v1/score/{ontem}')
if nhl:
    jogos = nhl.get('games') or []
    print(f'S| nhl placar {ontem}: {len(jogos)} jogos', flush=True)
    if jogos:
        gid = jogos[0].get('id')
        bx = get('nhl boxscore', f'https://api-web.nhle.com/v1/gamecenter/{gid}/boxscore')
        if bx:
            print(f'S| nhl boxscore {gid}: campos {sorted(bx.keys())[:30]}', flush=True)

print('S| fim', flush=True)
sys.exit(0)
