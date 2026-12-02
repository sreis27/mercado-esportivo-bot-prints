"""Teste local da fonte de placar fora do ar (ESPN recusando o robô), sem rede.

Em 02/12/2026 a ESPN passou a recusar o robô às 14h42: o robô achava que os jogos tinham sumido, apagava os jogos que
já tinha achado ("não achei o jogo", com a próxima olhada 3 h depois) e o painel parava de mostrar os jogos ao vivo.
Confere: a recusa vira pausa (sem insistir), a pausa cresce e tem teto, a volta limpa tudo, e com a fonte fora a
apuração não mexe nas apostas e o painel diz que o placar parou, com os jogos que já começaram.
"""
import os, sys, json, re, io, copy, contextlib
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import requests
import apurador as m

falhas = []
def confere(nome, obtido, esperado):
    ok = obtido == esperado
    if not ok:
        falhas.append(nome)
    print(('ok  ' if ok else 'FALHA ') + nome + ('' if ok else f'  obtido={obtido!r} esperado={esperado!r}'))

RELOGIO = [datetime(2026, 11, 9, 18, 0, tzinfo=timezone.utc)]
m.agora_utc = lambda: RELOGIO[0]
m.time.time = lambda: RELOGIO[0].timestamp()
m.time.sleep = lambda *_: None
def anda(**k):
    RELOGIO[0] += timedelta(**k)

def roda(fn):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn()
    return buf.getvalue(), r

# ---------- a ESPN de mentira, no nível do HTTP (o espn() de verdade roda)
def time_(tid, nome, casa, placar):
    return {'id': tid, 'homeAway': 'home' if casa else 'away', 'score': str(placar),
            'team': {'id': tid, 'displayName': nome, 'shortDisplayName': nome, 'name': nome, 'abbreviation': nome[:3].upper()}, 'linescores': []}
def ev(eid, data, st, estado, detalhe, a, b):
    tipo = {'name': st, 'completed': st.startswith('STATUS_F'), 'state': estado, 'shortDetail': detalhe}
    return {'id': eid, 'date': data, 'season': {'slug': 'liga'},
            'competitions': [{'id': eid, 'date': data, 'competitors': [a, b], 'status': {'type': tipo}, 'details': []}], 'status': {'type': tipo}}
PRE = ev('e7', '2026-11-09T19:00Z', 'STATUS_SCHEDULED', 'pre', '2:00 PM', time_('112', 'Lazio', True, 0), time_('114', 'Napoli', False, 0))
FUT = {'20261109': [copy.deepcopy(PRE)]}
NEGA = [None]               # None = responde; senão o código HTTP da recusa, ou uma exceção pra levantar
PEDIDOS = []
class Resposta:
    def __init__(self, codigo, dados=None, texto=None):
        self.status_code, self._dados, self._texto = codigo, dados, texto
    def json(self):
        if self._texto is not None:
            return json.loads(self._texto)
        return self._dados
def get_falso(url, timeout=None):
    PEDIDOS.append(url)
    if isinstance(NEGA[0], Exception):
        raise NEGA[0]
    if NEGA[0] == 'html':
        return Resposta(200, texto='<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD></HTML>')
    if NEGA[0]:
        return Resposta(NEGA[0], texto='<HTML>Access Denied</HTML>')
    mm = re.search(r'/sports/(.+?)/(scoreboard|summary)\?(?:dates=(\d+)|event=(\w+))', url)
    cam, tipo, d, e = mm.groups()
    if tipo == 'scoreboard':
        return Resposta(200, {'events': copy.deepcopy({'soccer/all': FUT}.get(cam, {}).get(d, []))})
    return Resposta(404)
m.SES.get = get_falso

def zera_fonte():
    m.FONTE.update(fora_desde=None, ate=0.0, espera=0, motivo='', falhas=0, log=0.0)

# ---------- 1) a recusa, a pausa e a volta
URL = f'{m.ESPN}/soccer/all/scoreboard?dates=20261109&limit=900'
zera_fonte(); PEDIDOS.clear(); NEGA[0] = 403
saida, r = roda(lambda: m.espn(URL))
confere('recusa (403): devolve nada e não insiste na hora', (r, len(PEDIDOS)), (None, 1))
confere('recusa: o robô sabe desde quando e por quê', (m.fonte_fora(), m.FONTE['motivo']), (RELOGIO[0], 'HTTP 403'))
confere('recusa: escreve no log uma vez', ('PLACAR FORA' in saida, 'HTTP 403' in saida), (True, True))
saida, r = roda(lambda: m.espn(URL))
confere('em pausa: nem pergunta', (r, len(PEDIDOS), saida), (None, 1, ''))
anda(minutes=5, seconds=1)
saida, r = roda(lambda: m.espn(URL))
confere('pausa acabou: pergunta uma vez; recusou de novo, a pausa dobra', (r, len(PEDIDOS), m.FONTE['espera']), (None, 2, 600))
confere('recusa repetida não enche o log', saida, '')
for _ in range(6):
    anda(seconds=m.FONTE['espera'] + 1)
    roda(lambda: m.espn(URL))
confere('a pausa tem teto de 30 min', m.FONTE['espera'], 1800)
anda(minutes=31); NEGA[0] = None
saida, r = roda(lambda: m.espn(URL))
confere('a fonte voltou: devolve o placar e limpa a pausa', (len(r['events']), m.fonte_fora(), m.em_pausa()), (1, None, False))
confere('a volta fica no log', 'PLACAR VOLTOU' in saida, True)

zera_fonte(); PEDIDOS.clear(); NEGA[0] = 500
saida, r = roda(lambda: m.espn(URL))
confere('erro do servidor (500): tenta 3 vezes e pausa', (r, len(PEDIDOS), m.FONTE['motivo'], m.em_pausa()), (None, 3, 'HTTP 500', True))
zera_fonte(); PEDIDOS.clear(); NEGA[0] = requests.exceptions.ReadTimeout('demorou')
saida, r = roda(lambda: m.espn(URL))
confere('sem resposta: tenta 3 vezes e pausa', (r, len(PEDIDOS), m.FONTE['motivo']), (None, 3, 'ReadTimeout'))
zera_fonte(); PEDIDOS.clear(); NEGA[0] = 'html'
saida, r = roda(lambda: m.espn(URL))
confere('página no lugar do placar (200 sem JSON): conta como fora', (r, len(PEDIDOS), m.fonte_fora() is not None), (None, 3, True))
zera_fonte(); PEDIDOS.clear(); NEGA[0] = None
saida, r = roda(lambda: m.espn(f'{m.ESPN}/soccer/all/summary?event=e7'))
confere('404 de um dado que não existe não é fonte fora', (r, m.fonte_fora(), len(PEDIDOS)), (None, None, 1))

# ---------- 2) a apuração e o painel com a fonte fora
APOSTA = {'id': 'a1', 'esporte_id': 'Futebol', 'tipo_aposta': 'Simples', 'mercado': '', 'evento': 'Lazio x Napoli', 'entrada': 'Over 2.5',
          'status': 'PENDING', 'data_evento': '2026-11-09', 'odd': '1.90', 'moeda': 'BRL', 'stake_unidades': 1.0, 'stake_reais': 500,
          'stake_usd': None, 'lucro_unidades': None, 'lucro_reais': None, 'lucro_usd': None, 'bookie_id': 'k1'}
FICHA = [dict(esp='futebol', a='Lazio', b='Napoli', tipo='total', met='gols', lado='over', linha=2.5)]
TABELA, AVISOS_T = {}, {}
def sb_get_falso(path):
    if path.startswith('esportes'):
        return [{'id': 'Futebol', 'nome': 'Futebol'}]
    if path.startswith('bookies'):
        return [{'id': 'k1', 'nome': '1win'}]
    if path.startswith('apostas?'):
        return [dict(APOSTA)] if ('offset=0' in path or 'id=in.(' in path) else []
    if path.startswith('apuracoes?'):
        if 'status_proposto=not.is.null' in path:
            return []
        return [copy.deepcopy(v) for v in TABELA.values()]
    if path.startswith('apuracao_divergencias?') or path.startswith('apuracao_avisos?'):
        return []
    raise AssertionError(path)
def sb_grava_falso(linhas):
    for l in linhas:
        TABELA[l['aposta_id']] = copy.deepcopy(l)
m.sb_get, m.sb_grava = sb_get_falso, sb_grava_falso
m.pergunta = lambda cli, sistema, conteudo, max_tokens, uso: json.dumps(
    [{'i': it['i'], 'pernas': FICHA, 'duvida': ''} for it in json.loads(conteudo)] if uso == 'ficha' else [])
class Ok:
    def raise_for_status(self): pass
    def json(self): return {}
def post_falso(url, **k):
    assert '/rest/v1/apuracao_avisos' in url, url
    for l in json.loads(k['data'].decode('utf-8')):
        AVISOS_T[l['chave']] = l
    return Ok()
m.requests.post = post_falso
TG = []
def tg_falso(metodo, **campos):
    TG.append((metodo, campos))
    return {'message_id': 1000 + len(TG)}
m.tg = tg_falso
m.TG_MODO, m.TG_TOKEN, m.TG_CHAT, m.TG_DESDE = 'ligado', 'x', '-100', None
m.MEM.clear(); m.MEM_OK[0] = False; m.URGENTE.clear(); m.ENVIOS.clear(); m.JA_PERGUNTEI.clear(); m.JA_ADIANTE.clear()
m.DIV.update(quando=None, lista=None)
zera_fonte(); NEGA[0] = None; FUT['20261109'][0] = copy.deepcopy(PRE)

RELOGIO[0] = datetime(2026, 11, 9, 18, 0, tzinfo=timezone.utc)
roda(lambda: m.ciclo(None))
achou = copy.deepcopy(TABELA['a1'])
confere('antes: o robô achou o jogo e espera ele acabar', (achou['classe'], [g['id'] for g in achou['jogos']]), ('nao_terminou', ['e7']))
roda(m.avisos)
painel = [c['text'] for x, c in TG if x == 'sendMessage']
confere('antes: painel com o jogo a seguir, sem aviso de placar', ('Lazio x Napoli' in painel[0], 'Placar ao vivo parado' in painel[0]), (True, False))

# a ESPN passa a recusar o robô; o jogo começa
NEGA[0] = 403
FUT['20261109'][0] = ev('e7', '2026-11-09T19:00Z', 'STATUS_FIRST_HALF', 'in', "34'", time_('112', 'Lazio', True, 1), time_('114', 'Napoli', False, 0))
RELOGIO[0] = datetime(2026, 11, 9, 19, 36, tzinfo=timezone.utc)
antes = len(TG)
roda(m.avisos)
novas = TG[antes:]
confere('fonte fora: nenhuma mensagem nova de jogo (sem placar, não inventa)', [x for x, c in novas if x == 'sendMessage'], [])
editado = [c['text'] for x, c in novas if x == 'editMessageText']
confere('fonte fora: o painel é editado sem som', len(editado), 1)
print('--- painel com a fonte fora:'); print(editado[0] if editado else '')
confere('fonte fora: o painel diz desde quando o placar parou',
        '⚠️ Placar ao vivo parado desde 16:36: a ESPN não está respondendo ao robô. Os avisos dos jogos voltam sozinhos quando ela responder.'
        in (editado[0] if editado else ''), True)
confere('fonte fora: o jogo que já começou aparece, sem placar', '▶️ Já começaram (sem placar)\n⚽ 16:00 Lazio x Napoli · 1 entrada' in (editado[0] if editado else ''), True)

# a hora de olhar a aposta chega com a fonte fora
RELOGIO[0] = datetime(2026, 11, 9, 20, 56, tzinfo=timezone.utc)
m.FONTE['ate'] = 0.0                        # a pausa acabou: o ciclo pergunta (e leva outra recusa)
saida, _ = roda(lambda: m.ciclo(None))
depois = TABELA['a1']
confere('fonte fora: a aposta não vira "não achei o jogo" e guarda o jogo achado',
        (depois['classe'], [g['id'] for g in depois['jogos']], depois['proxima_em']), ('nao_terminou', ['e7'], achou['proxima_em']))
confere('fonte fora: o "já tentei" não fica marcado', (sorted(m.JA_PERGUNTEI), sorted(m.JA_ADIANTE)), ([], []))
confere('fonte fora: a linha do ciclo diz que adiou', 'placar fora desde 16:36 (HTTP 403): 1 adiada(s)' in saida, True)
PEDIDOS.clear()
saida, _ = roda(lambda: m.ciclo(None))
confere('em pausa: o ciclo nem pergunta à fonte e adia a aposta', (len(PEDIDOS), '1 adiada(s)' in saida), (0, True))

# a ESPN volta; o jogo acabou
NEGA[0] = None
FUT['20261109'][0] = ev('e7', '2026-11-09T19:00Z', 'STATUS_FULL_TIME', 'post', 'FT', time_('112', 'Lazio', True, 2), time_('114', 'Napoli', False, 1))
RELOGIO[0] = datetime(2026, 11, 9, 21, 40, tzinfo=timezone.utc)
m.FONTE['ate'] = 0.0
roda(lambda: m.ciclo(None))
confere('a fonte voltou: a aposta é apurada', (TABELA['a1']['status_proposto'], m.fonte_fora()), ('WON', None))
antes = len(TG)
roda(m.avisos)
editado = [c['text'] for x, c in TG[antes:] if x == 'editMessageText' and c['text'].startswith('📅')]
confere('a fonte voltou: o aviso some do painel', bool(editado) and 'Placar ao vivo parado' not in editado[-1], True)

print('\nFALHAS:', falhas)
sys.exit(1 if falhas else 0)
