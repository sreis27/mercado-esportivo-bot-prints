"""Teste local da segunda fonte de placar (Highlightly), sem rede: HTTP, banco, modelo, Telegram e relógio de mentira.

1) a leitura: situação do jogo, tempos e ordem dos gols, estatísticas e jogadores no formato que o apurador já usa;
2) a cota: a lista do dia lida uma vez, os jogos do mesmo país num pedido só, o passo que faz a cota durar, o fim da cota,
   a chave recusada, a cota separada ou uma só pros dois esportes;
3) o robô inteiro com a ESPN recusando: acha o jogo, avisa que começou, edita o placar, dá o resultado e propõe;
4) o ensaio: faz tudo isso só no log, sem gravar e sem mandar nada.
5) os números dos jogadores da NBA na mensagem do jogo: no intervalo, no 4º quarto e no fim, só se a cota der;
6) a dupla que só traz os nomes dos jogadores, em jogos diferentes da mesma noite: aparece nos dois jogos, desde o começo.
"""
import os, sys, json, re, io, copy, contextlib
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ['HIGHLIGHTLY_KEY'] = 'chave-de-mentira-123'
os.environ['HIGHLIGHTLY_MODO'] = 'ligado'
import apurador as m
import highlightly as h

falhas = []
def confere(nome, obtido, esperado):
    ok = obtido == esperado
    if not ok:
        falhas.append(nome)
    print(('ok  ' if ok else 'FALHA ') + nome + ('' if ok else f'\n   obtido   = {obtido!r}\n   esperado = {esperado!r}'))

UTC = timezone.utc
RELOGIO = [datetime(2026, 11, 9, 18, 0, tzinfo=UTC)]
m.agora_utc = lambda: RELOGIO[0]
m.time.time = lambda: RELOGIO[0].timestamp()
m.time.sleep = lambda *_: None
def anda(**k):
    RELOGIO[0] += timedelta(**k)
def as_(hora, minuto=0, dia=9):
    RELOGIO[0] = datetime(2026, 11, dia, hora, minuto, tzinfo=UTC)

SAIDA = []
def roda(fn):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn()
    SAIDA.append(buf.getvalue())
    return buf.getvalue(), r

# ---------- a Highlightly de mentira
def fut(i, casa, fora, quando, pais='IT', liga=(135, 'Serie A'), desc='Not started', placar=None, minuto=None, **mais):
    return dict({'id': i, 'round': 'Regular Season - 11', 'date': quando, 'country': {'code': pais, 'name': {'IT': 'Italy', 'ES': 'Spain', 'BR': 'Brazil', 'NL': 'Netherlands'}[pais], 'logo': 'x'},
                 'homeTeam': {'id': i * 10 + 1, 'name': casa, 'logo': 'x'}, 'awayTeam': {'id': i * 10 + 2, 'name': fora, 'logo': 'x'},
                 'league': {'id': liga[0], 'season': 2026, 'name': liga[1], 'logo': 'x'},
                 'state': {'clock': minuto, 'description': desc, 'score': {'current': placar, 'penalties': None}}}, **mais)
def nba(i, casa, fora, quando, desc='Not started', q=((), ()), periodo=None, relogio=None):
    t = lambda n, k: {'id': i * 10 + k, 'logo': 'x', 'name': n.split()[-1], 'displayName': n, 'abbreviation': n[:3].upper()}
    return {'id': i, 'round': None, 'date': quando, 'season': 2026, 'league': 'NBA', 'homeTeam': t(casa, 1), 'awayTeam': t(fora, 2),
            'state': {'description': desc, 'period': periodo, 'clock': relogio, 'score': {'homeTeam': list(q[0]), 'awayTeam': list(q[1])}}}
JOGOS = {'soccer': {}, 'nba': {}}          # host -> {id: jogo}
BOX = {}                                    # (host, id) -> resposta do box-score
COTA = {'limite': 100, 'soccer': 100, 'nba': 100, 'junta': False}
NEGA = {}                                   # host -> código HTTP
PEDIDOS = []
class Resposta:
    def __init__(self, codigo, dados=None, cab=None):
        self.status_code, self._dados, self.headers = codigo, dados, cab or {}
    def json(self):
        if self._dados is None:
            raise ValueError('sem json')
        return copy.deepcopy(self._dados)
class Sessao:
    def get(self, url, params=None, headers=None, timeout=None):
        assert headers == {'x-rapidapi-key': 'chave-de-mentira-123'}, headers
        host, cam = re.match(r'https://(\w+)\.highlightly\.net(/.*)', url).groups()
        PEDIDOS.append((host, cam, dict(params or {})))
        bolso = 'soccer' if COTA['junta'] else host
        if NEGA.get(host):
            return Resposta(NEGA[host], {'message': 'Invalid API key chave-de-mentira-123'}, {})
        cab = lambda: {'x-ratelimit-requests-limit': str(COTA['limite']), 'x-ratelimit-requests-remaining': str(COTA[bolso])}
        if COTA[bolso] <= 0:
            return Resposta(429, {'message': 'You have exceeded the DAILY quota'}, cab())
        COTA[bolso] -= 1
        if cam == '/matches':
            fuso = {'America/Sao_Paulo': -3, 'America/New_York': -5}[params['timezone']]
            do_dia = [j for j in JOGOS[host].values()
                      if str((h.de_iso(j['date']) + timedelta(hours=fuso)).date()) == params['date']
                      and params.get('countryCode') in (None, (j.get('country') or {}).get('code'))
                      and params.get('leagueId') in (None, (j.get('league') or {}).get('id') if isinstance(j.get('league'), dict) else None)]
            assert host != 'nba' or params.get('league') == 'NBA'
            fatia = do_dia[params['offset'] if 'offset' in params else 0:][:params['limit']]
            curtos = [{k: v for k, v in j.items() if k not in ('events', 'statistics')} for j in fatia]
            return Resposta(200, {'data': curtos, 'pagination': {'totalCount': len(do_dia), 'offset': params.get('offset', 0), 'limit': params['limit']},
                                  'plan': {'tier': 'BASIC', 'message': 'ok'}}, cab())
        mm = re.match(r'/matches/(\d+)$', cam)
        if mm:
            j = JOGOS[host].get(int(mm.group(1)))
            return Resposta(200, [j], cab()) if j else Resposta(404, {'message': 'not found'}, cab())
        mm = re.match(r'/box-score/(\d+)$', cam)
        b = BOX.get((host, int(mm.group(1))))
        return Resposta(200, b, cab()) if b else Resposta(404, {'message': 'not found'}, cab())

LOG = []
def nova(**k):
    LOG.clear(); PEDIDOS.clear(); NEGA.clear(); COTA.update(limite=100, soccer=100, nba=100, junta=False); COTA.update(k)
    return h.Highlightly('chave-de-mentira-123', m.norm, lambda *a: LOG.append(' '.join(map(str, a))), agora=lambda: RELOGIO[0], sessao=Sessao(), dorme=lambda s: None)

# ---------- 1) a leitura
D9 = date(2026, 11, 9)
def situ(esp, e):
    n = h.normaliza(esp, e, D9, m.norm)
    return n['status'], n['completo'], n['estado'], n['detalhe'], tuple(t['placar'] for t in n['times'])
confere('futebol ao vivo: minuto e placar', situ('futebol', fut(7, 'Lazio', 'Napoli', '2026-11-09T19:00:00.000Z', desc='First half', placar='1 - 0', minuto=23)),
        ('STATUS_FIRST_HALF', False, 'in', "23'", (1, 0)))
confere('futebol no intervalo', situ('futebol', fut(7, 'Lazio', 'Napoli', '2026-11-09T19:00:00.000Z', desc='Half time', placar='1 - 0', minuto=45))[1:4], (False, 'in', 'intervalo'))
confere('futebol acabado, com prorrogação e com pênaltis', [situ('futebol', fut(7, 'A', 'B', '2026-11-09T19:00:00.000Z', desc=d, placar='1 - 1'))[:3] for d in ('Finished', 'Finished after extra time', 'Finished after penalties')],
        [('STATUS_FULL_TIME', True, 'post'), ('STATUS_FINAL_AET', True, 'post'), ('STATUS_FINAL_PEN', True, 'post')])
confere('adiado não é acabado', situ('futebol', fut(7, 'A', 'B', '2026-11-09T19:00:00.000Z', desc='Postponed'))[:3], ('STATUS_POSTPONED', False, 'post'))
confere('situação que o robô não conhece conta como não começou', situ('futebol', fut(7, 'A', 'B', '2026-11-09T19:00:00.000Z', desc='Coisa nova'))[:3], ('STATUS_SCHEDULED', False, 'pre'))
confere('NBA ao vivo: o quarto e a soma dos quartos', situ('nba', nba(8, 'Los Angeles Lakers', 'Utah Jazz', '2026-11-10T00:30:00.000Z', 'In progress', ((30, 25, 9), (28, 28, 11)), 3, '7:12')),
        ('STATUS_IN_PROGRESS', False, 'in', '3º quarto', (64, 67)))
confere('NBA acabada, com prorrogação: 5 períodos', (lambda n: (n['status'], n['completo'], [len(t['linhas']) for t in n['times']], n['times'][0]['vn'], n['times'][0]['abrev']))(
        h.normaliza('nba', nba(8, 'Los Angeles Lakers', 'Utah Jazz', '2026-11-10T00:30:00.000Z', 'Finished after extra time', ((30, 25, 20, 25, 10), (28, 28, 20, 24, 9))), D9, m.norm)),
        ('STATUS_FINAL', True, [5, 5], sorted({m.norm('Los Angeles Lakers'), m.norm('Lakers')}), 'los'))
n = h.normaliza('futebol', fut(7, 'Chelsea W', 'Arsenal W', '2026-11-09T19:00:00.000Z'), D9, m.norm)
confere('time feminino pelo nome: entra como feminino, com o nome limpo', (m.eh_fem(n), n['times'][0]['vn']), (True, [m.norm('Chelsea')]))
confere('sub-21, time B e reserva marcados', [h.eh_base(x) for x in ('Chelsea U21', 'Real Madrid II', 'Barcelona B', 'Jong Ajax', 'Botafogo', 'Bologna')], [True, True, True, True, False, False])

def g(minuto, tid, tipo='Goal'):
    return {'time': str(minuto), 'type': tipo, 'team': {'id': tid, 'name': 'x'}, 'player': 'P'}
confere('tempos e placar corrido (com acréscimo do 1º tempo)', h.conta_gols([g(80, 2), g('45+2', 1), g(10, 1), g(30, 1, 'Yellow Card')], '1', '2', (2, 1)),
        ([[2, 0], [0, 1]], [(1, 0), (2, 0), (2, 1)]))
confere('gol contra vem com o time que fez: o robô acerta de quem é', h.conta_gols([g(10, 1, 'Own Goal'), g(20, 2)], '1', '2', (0, 2)), ([[0, 0], [2, 0]], [(0, 1), (0, 2)]))
confere('gol contra vem com o time que ganhou o gol: também', h.conta_gols([g(10, 2, 'Own Goal'), g(20, 2)], '1', '2', (0, 2)), ([[0, 0], [2, 0]], [(0, 1), (0, 2)]))
confere('gols que não fecham com o placar: não diz nada', h.conta_gols([g(10, 1)], '1', '2', (2, 0)), (None, None))
confere('gol anulado pelo VAR sai da conta', h.conta_gols([g(10, 1), g(11, 1, 'VAR Goal Cancelled'), g(60, 2)], '1', '2', (0, 1)), ([[0, 0], [0, 1]], [(0, 1)]))
e = {'events': [g(30, 1, 'Yellow Card'), g(50, 2, 'Yellow Card'), g(60, 2, 'Yellow Card')],
     'statistics': [{'team': {'id': 1}, 'statistics': [{'displayName': 'Corners', 'value': 7}, {'displayName': 'Shots on target', 'value': 5}, {'displayName': 'Shots off target', 'value': 4}, {'displayName': 'Blocked shots', 'value': 2}, {'displayName': 'Possession', 'value': 0.61}]},
                    {'team': {'id': 2}, 'statistics': [{'displayName': 'Corners', 'value': 2}, {'displayName': 'Yellow cards', 'value': 2}]}]}
confere('estatística: escanteios, chutes somados e cartões dos lances', h.estatisticas(e, '1', '2'),
        {'1': {'wonCorners': 7.0, 'shotsOnTarget': 5.0, 'totalShots': 11.0, 'yellowCards': 1.0, 'redCards': 0.0}, '2': {'wonCorners': 2.0, 'yellowCards': 2.0, 'redCards': 0.0}})

# ---------- 2) a cota
as_(18)
JOGOS['soccer'] = {i: fut(i, f'Time {i}', f'Outro {i}', '2026-11-09T19:00:00.000Z', pais=['IT', 'ES', 'BR', 'NL'][i % 4], liga=(100 + i % 4, 'L')) for i in range(1, 251)}
c = nova()
r = c.lista('futebol', D9)
confere('a lista do dia vem em páginas de 100, até o fim', (len(r), [p[2]['offset'] for p in PEDIDOS], PEDIDOS[0][2]['timezone']), (250, [0, 100, 200], 'America/Sao_Paulo'))
c.lista('futebol', D9)
confere('a segunda leitura da mesma lista não gasta consulta', (len(PEDIDOS), c.resta('futebol')), (3, 97))
def alvo(*ids):
    return [c.jogo('futebol', f'hl{i}') for i in ids]
ped = c.cobre('futebol', alvo(4, 8, 12, 1, 2))
confere('os do mesmo país vão num pedido só; o jogo sozinho, pelo número', sorted((p[0], p[1].get('countryCode') or p[1].get('leagueId')) for p in ped),
        [('/matches', 100), ('/matches/1', None), ('/matches/2', None)])
JOGOS['nba'] = {i: nba(i, f'Casa {i}', f'Fora {i}', '2026-11-10T00:30:00.000Z') for i in range(1, 9)}
c.lista('nba', D9)
confere('a rodada da NBA inteira cabe num pedido', [(p[0], p[1]['league'], len(p[2])) for p in c.cobre('nba', c.lista('nba', D9))], [('/matches', 'NBA', 8)])

as_(0, 40, dia=10)
for j in JOGOS['nba'].values():
    j['state'].update(description='In progress', period=1, score={'homeTeam': [5], 'awayTeam': [3]})
PEDIDOS.clear()
antes = COTA['nba']
passos, fim_da_noite = 0, datetime(2026, 11, 10, 3, 20, tzinfo=UTC)
while RELOGIO[0] < fim_da_noite:
    passos += c.acompanha('nba', c.lista('nba', D9))
    anda(minutes=2)
confere('a noite da NBA inteira cabe na cota, com o placar a cada poucos minutos', (passos == len(PEDIDOS), 35 <= passos <= 96, COTA['nba'] >= 4), (True, True, True))
print(f'      ({passos} leituras em 160 minutos; sobraram {COTA["nba"]} de {antes})')
confere('o placar entrou no jogo que já estava na mão', (c.jogo('nba', 'hl1')['estado'], c.jogo('nba', 'hl1')['times'][0]['placar']), ('in', 5))

as_(1, 0, dia=10)
c = nova(nba=3)
c.lista('nba', D9)
for _ in range(3):
    c.rele('nba', c.lista('nba', D9))
confere('acabou a cota: para de perguntar e diz por quê', (c.em_pausa('nba'), c.cota['nba']['motivo'], c.recado('nba')), (True, h.ACABOU, h.ACABOU + '; volta sozinho às 21h'))
n0 = len(PEDIDOS)
c.rele('nba', c.lista('nba', D9)); c.acompanha('nba', c.lista('nba', D9))
confere('em pausa não gasta pedido', len(PEDIDOS), n0)
as_(0, 5, dia=11); COTA['nba'] = 100
c.rele('nba', c.lista('nba', D9))
confere('a cota renovou: volta sozinho', (c.em_pausa('nba'), c.fora('nba'), c.resta('nba'), any('PLACAR VOLTOU' in x for x in LOG)), (False, None, 99, True))

c = nova(); NEGA['nba'] = 401
r = c.lista('nba', D9)
confere('chave recusada: não insiste, pausa uma hora e diz no log, sem mostrar a chave', (r, len(PEDIDOS), c.em_pausa('nba'), any('HTTP 401' in x for x in LOG), any('chave-de-mentira' in x for x in LOG)), (None, 1, True, True, False))
confere('a outra fonte segue: o futebol não para por causa da NBA', c.em_pausa('futebol'), False)

as_(18); JOGOS['soccer'] = {1: fut(1, 'A', 'B', '2026-11-09T19:00:00.000Z')}
c = nova()
for _ in range(3):
    c.pede('nba', '/matches', {'date': '2026-11-09', 'timezone': 'America/New_York', 'limit': 100, 'league': 'NBA'}); c.pede('futebol', '/matches/1')
confere('cota separada por esporte: o robô percebe', (c.junta, c.resta('nba'), c.resta('futebol')), (False, 97, 97))
c = nova(junta=True)
for _ in range(3):
    c.pede('nba', '/matches', {'date': '2026-11-09', 'timezone': 'America/New_York', 'limit': 100, 'league': 'NBA'}); c.pede('futebol', '/matches/1')
confere('cota uma só pros dois: o robô percebe e conta junto', (c.junta, c.resta('nba'), c.resta('futebol')), (True, 94, 94))

# ---------- 3) o robô inteiro, com a ESPN recusando
class Recusa:
    status_code = 403
    def json(self): raise ValueError
ESPN_PEDIDOS = []
def espn_recusa(url, timeout=None):
    ESPN_PEDIDOS.append(url)
    return Recusa()
m.SES.get = espn_recusa

def aposta(i, evento, entrada, esporte='Futebol', status='PENDING', dia='2026-11-09'):
    return {'id': i, 'esporte_id': esporte, 'tipo_aposta': 'Simples', 'mercado': '', 'evento': evento, 'entrada': entrada, 'status': status, 'data_evento': dia, 'odd': '1.90',
            'moeda': 'BRL', 'stake_unidades': 1.0, 'stake_reais': 500, 'stake_usd': None, 'lucro_unidades': None, 'lucro_reais': None, 'lucro_usd': None, 'bookie_id': 'k1'}
FICHAS = {
    'Lazio x Napoli': [dict(esp='futebol', a='Lazio', b='Napoli', tipo='total', met='gols', lado='over', linha=2.5)],
    'Lazio x Napoli cantos': [dict(esp='futebol', a='Lazio', b='Napoli', tipo='total', met='escanteios', lado='over', linha=8.5)],
    'Lazio 1T': [dict(esp='futebol', a='Lazio', b='Napoli', tipo='1x2', lado='a', per='1t')],
    'Immobile': [dict(esp='futebol', a='Lazio', b='Napoli', tipo='jogador', jog='Ciro Immobile', met='chutes', lado='over', linha=2.5)],
    'Lakers': [dict(esp='nba', a='Lakers', b='Jazz', tipo='vencedor', lado='a')],
    'LeBron': [dict(esp='nba', jog='LeBron James', tipo='jogador', met='pontos+rebotes', lado='over', linha=30.5)],
    'Bruins': [dict(esp='nhl', a='Bruins', b='Rangers', tipo='vencedor', lado='a')],
}
APOSTAS = [aposta('f1', 'Lazio x Napoli', 'Over 2.5 gols'), aposta('f2', 'Lazio x Napoli cantos', 'Over 8.5 cantos'), aposta('f3', 'Lazio 1T', 'Lazio 1º tempo'),
           aposta('f4', 'Immobile', 'Immobile over 2.5 chutes'), aposta('f5', 'Lazio x Napoli', 'Over 2.5 gols (já marcada)', status='WON'),
           aposta('n1', 'Lakers', 'Lakers ML', 'NBA'), aposta('n2', 'LeBron', 'LeBron over 30.5 P+R', 'NBA'), aposta('h1', 'Bruins', 'Bruins ML', 'NHL')]
TABELA, AVISOS_T, TG = {}, {}, []
def sb_get_falso(path):
    if path.startswith('esportes'):
        return [{'id': x, 'nome': x} for x in ('Futebol', 'NBA', 'NHL')]
    if path.startswith('bookies'):
        return [{'id': 'k1', 'nome': '1win'}]
    if path.startswith('apostas?'):
        return copy.deepcopy(APOSTAS) if 'offset=0' in path else []
    if path.startswith('apuracoes?'):
        return [copy.deepcopy(v) for v in TABELA.values()]
    if path.startswith('apuracao_avisos?'):
        return []
    raise AssertionError(path)
class Ok:
    def raise_for_status(self): pass
    def json(self): return {}
def post_falso(url, **k):
    linhas = json.loads(k['data'].decode('utf-8'))
    if '/apuracao_avisos' in url:
        AVISOS_T.update({l['chave']: l for l in linhas})
    elif '/apuracoes' in url:
        TABELA.update({l['aposta_id']: l for l in linhas})
    else:
        raise AssertionError(url)
    return Ok()
m.requests.post = post_falso
def patch_falso(url, **k):
    raise AssertionError('não era pra mudar aposta: ' + url)
m.requests.patch = patch_falso
m.sb_get = sb_get_falso
m.pergunta = lambda cli, sistema, conteudo, max_tokens, uso: json.dumps(
    [{'i': it['i'], 'pernas': FICHAS[it['evento']], 'duvida': ''} for it in json.loads(conteudo)] if uso == 'ficha' else [])
def tg_falso(metodo, **campos):
    TG.append((metodo, campos))
    return {'message_id': 1000 + len(TG)}
m.tg = tg_falso
def limpa(modo):
    TABELA.clear(); AVISOS_T.clear(); TG.clear(); ESPN_PEDIDOS.clear(); AMB.clear()
    m.TG_MODO, m.TG_TOKEN, m.TG_CHAT, m.TG_DESDE, m.FECHAMENTO, m.DIVERGENCIAS = 'ligado', 'x', '-100', None, False, False
    m.MEM.clear(); m.MEM_OK[0] = False
    for x in (m.URGENTE, m.ENVIOS, m.JA_PERGUNTEI, m.JA_ADIANTE, m.LINHAS_ENSAIO, m.AMOSTRAS):
        x.clear()
    m.MEMORIA_ENSAIO.update(mem={}, urgente=set(), perguntei=set(), adiante=set())
    m.FONTE.update(fora_desde=None, ate=0.0, espera=0, motivo='', falhas=0, log=0.0)
    m.HL_MODO, m.HL = modo, nova()
    m.HL.log = m.log
AMB = {}
def textos(metodo=None):
    return [c.get('text', '') for k, c in TG if metodo in (None, k)]
def monta_jogos():
    JOGOS['soccer'] = {
        7: fut(7, 'Lazio', 'Napoli', '2026-11-09T19:45:00.000Z'), 9: fut(9, 'Lazio U20', 'Napoli U20', '2026-11-09T14:00:00.000Z', liga=(705, 'Campionato Primavera')),
        11: fut(11, 'Betis', 'Getafe', '2026-11-09T20:00:00.000Z', pais='ES', liga=(140, 'La Liga'))}
    JOGOS['nba'] = {21: nba(21, 'Los Angeles Lakers', 'Utah Jazz', '2026-11-10T00:30:00.000Z'), 22: nba(22, 'Boston Celtics', 'Miami Heat', '2026-11-10T00:00:00.000Z')}
    BOX.clear()

def passa(minutos, a_cada=2):
    """O laço do robô: ciclo a cada 5 min (ou na hora, com urgente) e avisos a cada 2."""
    fim = RELOGIO[0] + timedelta(minutes=minutos)
    while RELOGIO[0] < fim:
        if RELOGIO[0] >= AMB.get('ciclo', RELOGIO[0]) or m.URGENTE:
            roda(lambda: m.ciclo(None)); AMB['ciclo'] = RELOGIO[0] + timedelta(minutes=5)
        roda(m.avisos)
        anda(minutes=a_cada)

as_(18); monta_jogos(); limpa('ligado')
passa(4)
confere('acha o jogo na segunda fonte (o profissional, não o sub-20) e grava com o número dela',
        {i: [(x['id'], x['ia'], x['esp']) for x in (TABELA[i]['jogos'] or [])] for i in ('f1', 'f2', 'n1')}, {'f1': [('hl7', 0, 'futebol')], 'f2': [('hl7', 0, 'futebol')], 'n1': [('hl21', 0, 'nba')]})
confere('aposta de esporte sem fonte agora (hóquei) fica como estava, e a já marcada não gasta consulta', [(TABELA[i]['tentativas'] or 0, TABELA[i]['jogos']) for i in ('h1', 'f5')], [(0, None), (0, None)])
confere('jogador de NBA sem o jogo no texto espera a rodada', TABELA['n2']['classe'], 'aguarda')
painel = textos('sendMessage')[0]
confere('o painel do dia mostra os jogos a seguir, sem dizer que o placar parou', ('🕒 A seguir' in painel, '⚽ 16:45 Lazio x Napoli · 4 entradas' in painel, 'parado' in painel), (True, True, False))
confere('a ESPN é perguntada só pra saber se voltou', len(ESPN_PEDIDOS), 1)
gasto = len(PEDIDOS)
confere('antes dos jogos, só as listas do dia', gasto <= 5, True)
passa(90)
confere('esperando os jogos, não gasta consulta à toa', len(PEDIDOS) - gasto <= 1, True)

as_(19, 47); JOGOS['soccer'][7]['state'].update(description='First half', clock=2, score={'current': '0 - 0', 'penalties': None})
passa(12)
confere('o jogo começou: uma mensagem com as entradas', [t.split('\n')[0] for t in textos('sendMessage')[1:]], ["⚽ Começou · Lazio 0x0 Napoli · 2'"])
confere('a mensagem do jogo traz as 4 entradas', textos('sendMessage')[1].count('🎯'), 4)
as_(20, 10); JOGOS['soccer'][7]['state'].update(clock=24, score={'current': '1 - 0', 'penalties': None})
passa(20)
confere('saiu gol: a mensagem é editada com o placar', "⚽ Lazio 1x0 Napoli · 24'" in [t.split('\n')[0] for t in textos('editMessageText')], True)
as_(21, 42)
JOGOS['soccer'][7]['state'].update(description='Finished', clock=90, score={'current': '2 - 1', 'penalties': None})
passa(2)
JOGOS['soccer'][7].update(events=[g(20, 71), g('45+1', 72), g(77, 71), g(70, 72, 'Yellow Card')],
                          statistics=[{'team': {'id': 71}, 'statistics': [{'displayName': 'Corners', 'value': 6}]}, {'team': {'id': 72}, 'statistics': [{'displayName': 'Corners', 'value': 4}]}])
BOX[('soccer', 7)] = [{'team': {'id': 71}, 'players': [{'name': 'C. Immobile', 'fullName': 'Ciro Immobile', 'minutesPlayed': 90, 'isSubstitute': False, 'statistics': {'shotsTotal': 4, 'goalsScored': 1}}]},
                      {'team': {'id': 72}, 'players': [{'name': 'V. Osimhen', 'fullName': 'Victor Osimhen', 'minutesPlayed': 88, 'isSubstitute': False, 'statistics': {'shotsTotal': 2}}]}]
passa(26)
confere('o fim do jogo: gols, escanteios, 1º tempo e jogador apurados',
        {i: (TABELA[i]['status_proposto'], TABELA[i]['classe']) for i in ('f1', 'f2', 'f3', 'f4')},
        {'f1': ('WON', 'apurou'), 'f2': ('WON', 'apurou'), 'f3': ('LOST', 'apurou'), 'f4': ('WON', 'apurou')})
fim = [t for t in textos('sendMessage') if t.startswith('🏁')]
confere('a mensagem do resultado sai uma vez, com o de cada entrada', (len(fim), fim[0].split('\n')[0], fim[0].count('🟢'), fim[0].count('🔴')), (1, '🏁 Fim · Lazio 2x1 Napoli', 3, 1) if fim else None)

JOGOS['nba'][22]['state'].update(description='In progress', period=1, score={'homeTeam': [12], 'awayTeam': [9]})
as_(0, 33, dia=10)
JOGOS['nba'][21]['state'].update(description='In progress', period=1, clock='9:40', score={'homeTeam': [4], 'awayTeam': [6]})
passa(8)
confere('NBA: começou, com o quarto', '🏀 Começou · Los Angeles Lakers 4x6 Utah Jazz · 1º quarto' in [t.split('\n')[0] for t in textos('sendMessage')], True)
as_(2, 55, dia=10)
JOGOS['nba'][21]['state'].update(description='Finished', period=4, score={'homeTeam': [30, 20, 25, 26], 'awayTeam': [28, 20, 25, 20]})
JOGOS['nba'][22]['state'].update(description='Finished', period=4, score={'homeTeam': [30, 20, 25, 26], 'awayTeam': [28, 20, 25, 20]})
def pj(nome, pts, reb=0, minutos='34:12'):
    return {'player': {'id': 1, 'name': nome}, 'statistics': [{'name': 'Total Minutes Played', 'value': minutos}, {'name': 'Total Points Scored', 'value': pts}, {'name': 'Total Rebounds', 'value': reb}, {'name': 'Total Assists', 'value': 3}]}
BOX[('nba', 22)] = [{'team': {'id': 221}, 'boxScores': [pj('Jayson Tatum', 101)]}, {'team': {'id': 222}, 'boxScores': [pj('Bam Adebayo', 93)]}]
BOX[('nba', 21)] = [{'team': {'id': 211}, 'boxScores': [pj('LeBron James', 20, 8), pj('Outro Laker', 60)]}, {'team': {'id': 212}, 'boxScores': [pj('Um do Jazz', 93)]}]     # ainda sem o fim do jogo: a soma não fecha
passa(8)
confere('NBA: o vencedor sai na hora; o jogador espera a soma dos pontos fechar com o placar', (TABELA['n1']['status_proposto'], TABELA['n2']['status_proposto']), ('WON', None))
BOX[('nba', 21)][0]['boxScores'][0] = pj('LeBron James', 41, 8)
AMB['ciclo'] = RELOGIO[0]
for l in TABELA.values():
    l['proxima_em'] = None
passa(40)
confere('NBA: o jogador sem o jogo no texto é achado e apurado', (TABELA['n2']['status_proposto'], TABELA['n2']['jogos'][0]['id'], 'pontos+rebotes=49' in TABELA['n2']['motivo']), ('WON', 'hl21', True))
confere('o dia inteiro coube na cota grátis', (COTA['soccer'] > 0, COTA['nba'] > 0), (True, True))
print(f"      (futebol: {100 - COTA['soccer']} consultas; NBA: {100 - COTA['nba']})")
confere('nada mudou nas apostas e a chave não apareceu no log nem nas mensagens', any('chave-de-mentira' in x for x in SAIDA + textos()), False)

# a segunda fonte também parou: o painel diz qual esporte e por quê
as_(18); monta_jogos(); limpa('ligado'); COTA['soccer'] = 1
JOGOS['soccer'].update({i: fut(i, f'T{i}', f'O{i}', '2026-11-09T19:00:00.000Z') for i in range(100, 260)})
passa(4)
painel = textos('sendMessage')[0]
confere('acabou a cota do futebol: a aposta fica como estava e o painel diz', (TABELA['f1']['tentativas'] or 0, '⚠️ Placar do futebol parado desde 15:00: ' + h.ACABOU + '; volta sozinho às 21h.' in painel, 'Placar da NBA' in painel), (0, True, False))

# ---------- 4) o ensaio: nada sai do log
as_(19, 47); monta_jogos(); limpa('ensaio')
JOGOS['soccer'][7]['state'].update(description='First half', clock=2, score={'current': '0 - 0', 'penalties': None})
def ensaia(minutos):
    fim = RELOGIO[0] + timedelta(minutes=minutos)
    while RELOGIO[0] < fim:
        if RELOGIO[0] >= AMB.get('ciclo', RELOGIO[0]):
            roda(lambda: m.ciclo(None)); AMB['ciclo'] = RELOGIO[0] + timedelta(minutes=5)
        roda(m.avisos)
        with m.ensaio_hl():
            if RELOGIO[0] >= AMB.get('ciclo_e', RELOGIO[0]) or m.URGENTE:
                AMB['ciclo_e'] = RELOGIO[0] + timedelta(minutes=5); roda(lambda: m.ciclo(None))
            roda(m.avisos)
        anda(minutes=2)
SAIDA.clear()
ensaia(6)
antes = {i: copy.deepcopy(TABELA[i]) for i in TABELA}
JOGOS['soccer'][7]['state'].update(description='Finished', clock=90, score={'current': '3 - 1', 'penalties': None})
as_(21, 45)
ensaia(30)
tudo = '\n'.join(SAIDA)
confere('no ensaio o banco segue como a ESPN fora deixa: ninguém casado nem apurado', [(TABELA[i]['jogos'], TABELA[i]['status_proposto']) for i in ('f1', 'n1')], [(None, None), (None, None)])
confere('no ensaio só o painel de sempre vai pro grupo (e diz que a ESPN parou)', ([k for k, _ in TG if k == 'sendMessage'], 'a ESPN não está respondendo' in textos('sendMessage')[0]), (['sendMessage'], True))
confere('no log, o que o grupo receberia: o começo e o fim com o resultado', ('ENSAIO HL | ENSAIO [jogo:futebol:hl7] NOVA' in tudo, '🏁 Fim · Lazio 3x1 Napoli' in tudo, 'ENSAIO HL | PROPOSTA f1' in tudo), (True, True, True))
confere('a memória do ensaio não se mistura com a de verdade', (any(k.startswith('jogo:') for k in m.MEM), any(k.startswith('jogo:') for k in m.MEMORIA_ENSAIO['mem']), m.ENSAIANDO[0]), (False, True, False))
confere('as linhas do ensaio ficam só na memória', (m.LINHAS_ENSAIO['f1']['status_proposto'], TABELA['f1']['status_proposto']), ('WON', None))

# o laço de verdade do robô, com o ensaio ligado
as_(19, 47); monta_jogos(); limpa('ensaio'); SAIDA.clear()
JOGOS['soccer'][7]['state'].update(description='First half', clock=2, score={'current': '1 - 0', 'penalties': None})
class Chega(BaseException):
    pass
def dorme_e_anda(s=0):
    RELOGIO[0] += timedelta(seconds=s)
    if RELOGIO[0] > datetime(2026, 11, 9, 19, 58, tzinfo=UTC):
        raise Chega
m.time.sleep, m.cliente, m.SB_KEY = dorme_e_anda, lambda: None, 'x'
os.environ['ANTHROPIC_KEY'] = 'x'
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    try:
        m.main()
    except Chega:
        pass
m.time.sleep = lambda *_: None
tudo = buf.getvalue()
confere('o laço do robô roda com o ensaio junto, sem erro', ('ERRO' in tudo, 'segunda fonte de placar (Highlightly): ensaio' in tudo, tudo.count('ENSAIO HL | ciclo') >= 2, 'Lazio 1x0 Napoli' in tudo), (False, True, True, True))
confere('no log, um exemplo de cada resposta da fonte, sem a chave', ('ENSAIO HL | amostra [lista futebol · First half]' in tudo, 'ENSAIO HL | amostra [lista nba]' in tudo or 'amostra [lista nba · Not started]' in tudo, 'chave-de-mentira' in tudo), (True, True, False))
confere('o laço com o ensaio não mandou nada além do painel de sempre', [k for k, _ in TG if k == 'sendMessage'], ['sendMessage'])

# ---------- 5) os números dos jogadores com o jogo andando (AP_PARCIAIS)
perna = lambda jog, met, linha, lado='over', **k: dict(dict(esp='nba', a='Lakers', b='Jazz', tipo='jogador', jog=jog, met=met, lado=lado, linha=linha), **k)
confere('os pontos do jogo em que vale ler: do intervalo ao 3º quarto e do fim do 3º em diante',
        [h.marca(h.normaliza('nba', nba(8, 'A B', 'C D', '2026-11-10T00:30:00.000Z', d, ((1,), (2,)), per), D9, m.norm))
         for d, per in (('In progress', 1), ('In progress', 2), ('End period', 1), ('End period', 2), ('Half time', 2), ('In progress', 3), ('End period', 3), ('In progress', 4), ('In progress', 5), ('Finished', 4))],
        [None, None, None, 'intervalo', 'intervalo', 'intervalo', '4q', '4q', '4q', None])
confere('no futebol, não lê jogador com o jogo andando', h.marca(h.normaliza('futebol', fut(7, 'A', 'B', '2026-11-09T19:00:00.000Z', desc='Half time', placar='1 - 0', minuto=45), D9, m.norm)), None)
confere('quanto fez contra a linha: over, over batido, linha inteira, under, under estourado e a soma', [
        m.quanto_fez(perna('x', 'pontos', 12.5), 8.0), m.quanto_fez(perna('x', 'pontos', 12.5), 13.0), m.quanto_fez(perna('x', 'rebotes', 8), 8.0),
        m.quanto_fez(perna('x', 'pontos', 12.5, 'under'), 12.0), m.quanto_fez(perna('x', 'assistencias', 4, 'under'), 4.0), m.quanto_fez(perna('x', 'pontos+rebotes+assistencias', 30.5), 21.0)],
        ['8/13 pts', '13/13 pts ✅', '8/9 reb', '12 pts (até 12)', '4 ast (na linha)', '21/31 pts+reb+ast'])
confere('no fim do jogo, cada número sai com o ✅ ou o ❌ dele, e o que parou na linha inteira diz isso', [
        m.quanto_fez(perna('x', 'pontos', 12.5), 8.0, True), m.quanto_fez(perna('x', 'pontos', 12.5), 13.0, True), m.quanto_fez(perna('x', 'rebotes', 8), 8.0, True),
        m.quanto_fez(perna('x', 'pontos', 12.5, 'under'), 12.0, True), m.quanto_fez(perna('x', 'pontos', 12.5, 'under'), 13.0, True)],
        ['8/13 pts ❌', '13/13 pts ✅', '8 reb (na linha)', '12 pts (até 12) ✅', '13 pts (até 12) ❌'])

def pp(nome, pts, reb, ast, minutos=18):
    r = pj(nome, pts, reb, minutos); r['statistics'][3]['value'] = ast
    return r
def box21(lebron, davis, outros=(0, 0), kessler=(0, 0, 0, 0)):
    BOX[('nba', 21)] = [{'team': {'id': 211}, 'boxScores': [pp('LeBron James', *lebron), pp('Anthony Davis', *davis), pp('Outro Laker', outros[0], 0, 0)]},
                        {'team': {'id': 212}, 'boxScores': [pp('Walker Kessler', *kessler), pp('Um do Jazz', outros[1], 0, 0)]}]
def poe(desc, periodo, q):
    JOGOS['nba'][21]['state'].update(description=desc, period=periodo, clock='5:00', score={'homeTeam': list(q[0]), 'awayTeam': list(q[1])})
def leituras():
    return sum(1 for p in PEDIDOS if p[1].startswith('/box-score'))
def do_jogo():
    """O texto de agora da mensagem do jogo dos Lakers."""
    return ([t for t in textos() if 'Los Angeles Lakers' in t.split('\n')[0] and not t.startswith('🏁')] or [''])[-1]
APOSTAS_5 = [aposta('j1', 'Lakers x Jazz', 'LeBron 25+ pontos e 8+ rebotes', 'NBA'), aposta('j2', 'Lakers x Jazz dois', 'LeBron 5+ ast e Davis 10+ reb', 'NBA'),
             aposta('j3', 'Lakers x Jazz under', 'Kessler menos de 9.5 pontos', 'NBA'), aposta('j4', 'Lakers', 'Lakers ML', 'NBA'),
             aposta('j5', 'Lakers x Jazz duplo', 'LeBron James 8+ Assistências, LeBron James Duplo Duplo', 'NBA')]
FICHAS.update({'Lakers x Jazz': [perna('LeBron James', 'pontos', 24.5), perna('LeBron James', 'rebotes', 7.5)],
               'Lakers x Jazz dois': [perna('LeBron James', 'assistencias', 4.5), perna('Anthony Davis', 'rebotes', 9.5)],
               'Lakers x Jazz under': [perna('Walker Kessler', 'pontos', 9.5, 'under')],
               # do jeito que o modelo gravava antes: '8+' com a linha 8, e o duplo-duplo sem conta
               'Lakers x Jazz duplo': [perna('LeBron James', 'assistencias', 8), dict(esp='nba', a='Lakers', b='Jazz', tipo='outro')]})
def noite(parciais, cota=100):
    as_(0, 20, dia=10); monta_jogos(); limpa('ligado'); m.PARCIAIS = parciais; m.PARCIAL_LOG.clear(); SAIDA.clear()
    COTA['nba'] = cota
    APOSTAS[:] = copy.deepcopy(APOSTAS_5)
    passa(4)
    as_(0, 33, dia=10); poe('In progress', 1, ((4,), (6,)))
    passa(8)
    poe('In progress', 2, ((30, 9), (28, 11))); passa(16)
noite('ligado')
confere('no 1º e no 2º quarto não lê jogador: a mensagem é a de sempre', (leituras(), do_jogo().split('\n')[0], '↳' in do_jogo()), (0, '🏀 Los Angeles Lakers 39x39 Utah Jazz · 2º quarto', False))
box21((12, 4, 5), (10, 3, 1), (30, 45), (0, 0, 0, 0))
poe('Half time', 2, ((30, 25), (28, 28))); passa(8)
t = do_jogo().split('\n')
confere('no intervalo: uma leitura, e os números embaixo de cada entrada', (leituras(), t[0], re.sub(r'\d\d:\d\d', 'HH:MM', t[1])), (1, '🏀 Los Angeles Lakers 55x56 Utah Jazz · intervalo', '📊 Jogadores no intervalo (HH:MM)'))
confere('um jogador: só os números; dois: o nome na frente; quem não entrou; e a que não é de jogador fica sem a linha (as do mesmo jogador juntas)', [x for x in t[2:]],
        ['🎯 Lakers ML @1,90 · R$ 500,00 · 1win',
         '🎯 LeBron 25+ pontos e 8+ rebotes @1,90 · R$ 500,00 · 1win', '↳ 12/25 pts · 4/8 reb',
         '🎯 LeBron 5+ ast e Davis 10+ reb @1,90 · R$ 500,00 · 1win', '↳ LeBron James 5/5 ast ✅ · Anthony Davis 3/10 reb',
         '🎯 LeBron James 8+ Assistências, LeBron James Duplo Duplo @1,90 · R$ 500,00 · 1win', '↳ 5/8 ast · duplo-duplo 1/2 (12 pts, 4 reb, 5 ast)',
         '🎯 Kessler menos de 9.5 pontos @1,90 · R$ 500,00 · 1win', '↳ ainda não jogou'])
poe('In progress', 3, ((30, 25, 12), (28, 28, 9))); passa(14)
confere('no 3º quarto não lê de novo: o placar anda e os números do intervalo ficam', (leituras(), do_jogo().split('\n')[0], '📊 Jogadores no intervalo' in do_jogo(), '↳ 12/25 pts · 4/8 reb' in do_jogo()),
        (1, '🏀 Los Angeles Lakers 67x65 Utah Jazz · 3º quarto', True, True))
box21((22, 8, 7), (15, 8, 2), (40, 60), (4, 9, 0))
poe('In progress', 4, ((30, 25, 20, 5), (28, 28, 20, 4))); passa(14)
confere('no 4º quarto, a segunda leitura, uma só', (leituras(), '📊 Jogadores no 4º quarto' in do_jogo(), '↳ 22/25 pts · 8/8 reb ✅' in do_jogo(), '↳ 4 pts (até 9)' in do_jogo()), (2, True, True, True))
box21((27, 9, 8), (20, 12, 2), (54, 80), (12, 13, 0))
poe('Finished', 4, ((30, 25, 20, 26), (28, 28, 20, 16))); passa(1)
confere('o jogo acabou e o resultado ainda não saiu: ficam os últimos números', (do_jogo().split('\n')[0], '📊 Jogadores no 4º quarto' in do_jogo()), ('🏀 Los Angeles Lakers 101x92 Utah Jazz · fim de jogo', True))
passa(20)
fim = [t for t in textos('sendMessage') if t.startswith('🏁')]
confere('no fim, os números finais ao lado de cada resultado, os greens primeiro', [x for x in (fim or [''])[0].split('\n')],
        ['🏁 Fim · Los Angeles Lakers 101x92 Utah Jazz',
         '🟢 Lakers ML @1,90 · R$ 500,00 · 1win · green (robô)',
         '🟢 LeBron 25+ pontos e 8+ rebotes @1,90 · R$ 500,00 · 1win · green (robô)', '↳ 27/25 pts ✅ · 9/8 reb ✅',
         '🟢 LeBron 5+ ast e Davis 10+ reb @1,90 · R$ 500,00 · 1win · green (robô)', '↳ LeBron James 8/5 ast ✅ · Anthony Davis 12/10 reb ✅',
         '🔴 LeBron James 8+ Assistências, LeBron James Duplo Duplo @1,90 · R$ 500,00 · 1win · red (robô)', '↳ 8/8 ast ✅ · duplo-duplo 1/2 ❌ (27 pts, 9 reb, 8 ast)',
         '🔴 Kessler menos de 9.5 pontos @1,90 · R$ 500,00 · 1win · red (robô)', '↳ 12 pts (até 9) ❌'])
confere('a mensagem do jogo também fica com os números finais, e o jogo inteiro gastou 3 leituras de jogador', (do_jogo().split('\n')[0], '↳ 27/25 pts ✅ · 9/8 reb ✅' in do_jogo(), '📊' in do_jogo(), leituras()),
        ('🏀 Los Angeles Lakers 101x92 Utah Jazz · fim de jogo', True, False, 3))
confere('o dia coube na cota', COTA['nba'] > 0, True)
print(f"      (NBA: {100 - COTA['nba']} consultas)")

noite('ligado', cota=16)
box21((12, 4, 5), (10, 3, 1), (30, 45))
poe('Half time', 2, ((30, 25), (28, 28))); passa(20)
confere('cota curta: o placar vem primeiro, sem ler jogador', (leituras(), do_jogo().split('\n')[0], '↳' in do_jogo()), (0, '🏀 Los Angeles Lakers 55x56 Utah Jazz · intervalo', False))

noite('ensaio')
box21((12, 4, 5), (10, 3, 1), (30, 45))
poe('Half time', 2, ((30, 25), (28, 28))); passa(10)
tudo = '\n'.join(SAIDA)
confere('em ensaio, os números vão só pro log, uma vez por leitura', (leituras(), any('↳' in t for t in textos()), tudo.count('PARCIAL (só no log) [nba:hl21]'), '↳ 12/25 pts · 4/8 reb' in tudo), (1, False, 1, True))

noite('desligado')
box21((12, 4, 5), (10, 3, 1), (30, 45))
poe('Half time', 2, ((30, 25), (28, 28))); passa(10)
confere('desligado, nem lê', (leituras(), '↳' in do_jogo()), (0, False))
m.PARCIAIS = 'desligado'

# ---------- 6) a dupla só com os nomes, em dois jogos: um às 21h e outro à 0h30 (a mesma noite)
so = lambda jog, met, linha: dict(esp='nba', tipo='jogador', jog=jog, met=met, lado='over', linha=linha)
FICHAS.update({'Celtics x Heat': [dict(so('Jayson Tatum', 'pontos', 9.5), a='Celtics', b='Heat')], 'Suns x Nuggets': [dict(so('Devin Booker', 'pontos', 19.5), a='Suns', b='Nuggets')],
               'Dupla 10 e 20': [so('Jayson Tatum', 'pontos', 9.5), so('Jayson Tatum', 'rebotes', 4.5), so('Devin Booker', 'pontos', 19.5)],
               'Dupla 40 e 20': [so('Jayson Tatum', 'pontos', 39.5), so('Devin Booker', 'pontos', 19.5)]})
def dupla(i, evento, entrada, tipo='Dupla'):
    return dict(aposta(i, evento, entrada, 'NBA'), tipo_aposta=tipo, criado_em='2026-11-09T17:00:00+00:00')
APOSTAS_6 = [dupla('p1', 'Celtics x Heat', 'Tatum 10+ pts', 'Simples'), dupla('p2', 'Suns x Nuggets', 'Booker 20+ pts', 'Simples'),
             dupla('p3', 'Dupla 10 e 20', 'Jayson Tatum 10+ pts, 5+ reb + Devin Booker 20+ pts'), dupla('p4', 'Dupla 40 e 20', 'Jayson Tatum 40+ pts + Devin Booker 20+ pts')]
def poe_jogo(i, desc, periodo, casa, fora):
    JOGOS['nba'][i]['state'].update(description=desc, period=periodo, clock='5:00', score={'homeTeam': list(casa), 'awayTeam': list(fora)})
def box(i, *do_time):
    BOX[('nba', i)] = [{'team': {'id': i * 10 + 1 + n}, 'boxScores': [pp(*x) for x in t]} for n, t in enumerate(do_time)]
def ultimo(time_casa, comeco=''):
    """As linhas da última versão da mensagem deste jogo (a do resultado com o comeco '🏁')."""
    return ([t for t in textos() if time_casa in t.split('\n')[0] and t.startswith(comeco or '🏀')] or [''])[-1].split('\n')
as_(23, 40); limpa('ligado'); m.PARCIAIS = 'ligado'; m.PARCIAL_LOG.clear(); SAIDA.clear(); BOX.clear()
JOGOS['soccer'] = {}
JOGOS['nba'] = {22: nba(22, 'Boston Celtics', 'Miami Heat', '2026-11-10T00:00:00.000Z'), 23: nba(23, 'Phoenix Suns', 'Denver Nuggets', '2026-11-10T03:30:00.000Z')}
APOSTAS[:] = copy.deepcopy(APOSTAS_6)
passa(12)
confere('antes dos jogos, a dupla só com os nomes já sabe os dois jogos, pelas outras apostas', [(x['k'], x['id'], x['como']) for x in TABELA['p3']['jogos']], [(0, 'hl22', 'noite'), (1, 'hl22', 'noite'), (2, 'hl23', 'noite')])
as_(0, 4, dia=10); poe_jogo(22, 'In progress', 1, (5,), (4,)); passa(8)
confere('o jogo começou: cada dupla com o que é deste jogo e quem está no outro', ultimo('Celtics')[1:],
        ['🎯 Tatum 10+ pts @1,90 · R$ 500,00 · 1win', '🎯 Dupla: Jayson Tatum 10+ pts, 5+ reb (+ Devin Booker) @1,90 · R$ 500,00 · 1win', '🎯 Dupla: Jayson Tatum 40+ pts (+ Devin Booker) @1,90 · R$ 500,00 · 1win'])
box(22, [('Jayson Tatum', 8, 4, 1), ('Outro Celtic', 47, 0, 0)], [('Um do Heat', 50, 0, 0)])
poe_jogo(22, 'Half time', 2, (30, 25), (26, 24)); passa(8)
confere('no intervalo, os números só de quem joga aqui', [x for x in ultimo('Celtics') if x.startswith('↳')], ['↳ 8/10 pts', '↳ 8/10 pts · 4/5 reb', '↳ 8/40 pts'])
box(22, [('Jayson Tatum', 21, 7, 1), ('Outro Celtic', 80, 0, 0)], [('Um do Heat', 90, 0, 0)])
as_(2, 30, dia=10); poe_jogo(22, 'Finished', 4, (30, 25, 20, 26), (26, 24, 20, 20)); passa(20)
confere('o primeiro jogo acabou: uma segue viva pro da 0h30, a outra já é red', ultimo('Celtics', '🏁'),
        ['🏁 Fim · Boston Celtics 101x90 Miami Heat',
         '🟢 Tatum 10+ pts @1,90 · R$ 500,00 · 1win · green (robô)', '↳ 21/10 pts ✅',
         '🟢 Dupla: Jayson Tatum 10+ pts, 5+ reb (+ Devin Booker) @1,90 · R$ 500,00 · 1win · green nas pernas deste jogo; segue amanhã às 00:30 em Phoenix Suns x Denver Nuggets', '↳ 21/10 pts ✅ · 7/5 reb ✅',
         '🔴 Dupla: Jayson Tatum 40+ pts (+ Devin Booker) @1,90 · R$ 500,00 · 1win · red (robô)', '↳ 21/40 pts ❌'])
confere('o jogo da 0h30 é da mesma noite: a dupla viva não muda de dia, e a outra já tem o red', ([a['data_evento'] for a in APOSTAS], 'mudar a data' in ''.join(SAIDA), TABELA['p3']['status_proposto'], TABELA['p4']['status_proposto']), (['2026-11-09'] * 4, False, None, 'LOST'))
as_(3, 34, dia=10); poe_jogo(23, 'In progress', 1, (4,), (6,)); passa(8)
confere('no segundo jogo: a viva como entrada, a que já perdeu diz isso', ultimo('Suns')[1:],
        ['🎯 Booker 20+ pts @1,90 · R$ 500,00 · 1win', '🎯 Dupla: Devin Booker 20+ pts (+ Jayson Tatum) @1,90 · R$ 500,00 · 1win', '🔴 Dupla: Devin Booker 20+ pts (+ Jayson Tatum) @1,90 · R$ 500,00 · 1win · já red (robô)'])
box(23, [('Devin Booker', 28, 3, 6), ('Outro Sun', 72, 0, 0)], [('Um do Nuggets', 95, 0, 0)])
as_(6, 0, dia=10); poe_jogo(23, 'Finished', 4, (30, 25, 20, 25), (30, 20, 25, 20)); passa(20)
confere('o segundo acabou: a dupla fecha', ultimo('Suns', '🏁'),
        ['🏁 Fim · Phoenix Suns 100x95 Denver Nuggets',
         '🟢 Booker 20+ pts @1,90 · R$ 500,00 · 1win · green (robô)', '↳ 28/20 pts ✅',
         '🟢 Dupla: Devin Booker 20+ pts (+ Jayson Tatum) @1,90 · R$ 500,00 · 1win · green (robô)', '↳ 28/20 pts ✅',
         '🔴 Dupla: Devin Booker 20+ pts (+ Jayson Tatum) @1,90 · R$ 500,00 · 1win · red noutro jogo (robô)', '↳ 28/20 pts ✅'])
confere('leituras de jogador: 2 no primeiro jogo (o intervalo e o fim) e 1 no segundo (o fim), as mesmas que sem as duplas', leituras(), 3)
print(f"      (NBA: {100 - COTA['nba']} consultas)")
m.PARCIAIS = 'desligado'

print('\nFALHAS:', falhas)
sys.exit(1 if falhas else 0)
