"""Segunda fonte de placar do apurador: a Highlightly (highlightly.net), com chave e cota de consultas por dia.

Entra quando a ESPN está fora: em 02/12/2026 ela passou a recusar o robô, e o placar ao vivo parou. Cobre futebol e NBA
(98% das entradas); hóquei, futebol americano e luta seguem só com a ESPN.

A cota é curta (100 consultas por dia no plano grátis), então o jeito de perguntar é outro:
- a lista do dia é lida uma vez; depois só são relidos os jogos com aposta, juntando os do mesmo país ou liga num pedido só;
- o passo entre uma leitura e outra é o que a cota aguenta até o último jogo do dia: a noite da NBA inteira cabe num pedido;
- estatística e jogador só no fim do jogo, e só de jogo com aposta que precisa disso;
- na NBA, com aposta de jogador, os números dele também no intervalo e no 4º quarto, se a cota der sem atrasar o placar.

Os jogos saem no mesmo formato que o apurador usa com a ESPN, com o número começando por "hl" (não se confundem).
Aqui só tem leitura: nada de banco, nada de Telegram. A chave vem de fora e nunca vai pro log.
"""
import re, time, threading
from collections import Counter
from datetime import datetime, timedelta, timezone
import requests

UTC = timezone.utc
BRT = timezone(timedelta(hours=-3))
HOST = {'futebol': 'https://soccer.highlightly.net', 'nba': 'https://nba.highlightly.net'}
FUSO = {'futebol': 'America/Sao_Paulo', 'nba': 'America/New_York'}       # o dia da lista: o de Brasília no futebol, o da rodada na NBA
DUR = {'futebol': 115, 'nba': 150}                                       # minutos do início ao fim, em geral
PAGINA = 100                                                             # jogos por página, o máximo da fonte
PAGINAS_MAX = 25
COTA_PADRAO = 100                                                        # enquanto a fonte não disse quanto resta
PASSO_MIN, PASSO_MAX = 2, 45                                             # minutos entre uma leitura e outra dos jogos ao vivo
ASSENTA = {'futebol': 6, 'nba': 3}                                       # minutos do apito final até a estatística estar completa (a fonte a refaz a cada 5 e a cada 1)
RELE = {'futebol': timedelta(minutes=60), 'nba': timedelta(minutes=4)}   # veio faltando: pergunta de novo depois disso
TENTATIVAS = 4
PASSO_PARCIAL = 8                                                        # minutos: se ler os números dos jogadores no meio do jogo deixar o placar mais lento que isso, não lê
ACABOU = 'a cota de consultas do dia acabou'


# ------------------------------------------------------------------ situação do jogo
# descrição da fonte -> (nome que o apurador já conhece, acabou, estado, texto curto pra mensagem)
SITUACAO = {
    'not started': ('STATUS_SCHEDULED', False, 'pre', ''),
    'scheduled': ('STATUS_SCHEDULED', False, 'pre', ''),
    'to be announced': ('STATUS_SCHEDULED', False, 'pre', ''),
    'unknown': ('STATUS_SCHEDULED', False, 'pre', ''),
    'first half': ('STATUS_FIRST_HALF', False, 'in', '1º tempo'),
    'half time': ('STATUS_HALFTIME', False, 'in', 'intervalo'),
    'second half': ('STATUS_SECOND_HALF', False, 'in', '2º tempo'),
    'break time': ('STATUS_END_OF_REGULATION', False, 'in', 'intervalo'),
    'extra time': ('STATUS_OVERTIME', False, 'in', 'prorrogação'),
    'penalties': ('STATUS_SHOOTOUT', False, 'in', 'pênaltis'),
    'in progress': ('STATUS_IN_PROGRESS', False, 'in', 'ao vivo'),
    'end period': ('STATUS_END_PERIOD', False, 'in', 'fim do quarto'),
    'interrupted': ('STATUS_SUSPENDED', False, 'in', 'interrompido'),
    'suspended': ('STATUS_SUSPENDED', False, 'in', 'interrompido'),
    'finished': ('STATUS_FULL_TIME', True, 'post', 'fim'),
    'finished after extra time': ('STATUS_FINAL_AET', True, 'post', 'fim'),
    'finished after penalties': ('STATUS_FINAL_PEN', True, 'post', 'fim'),
    'postponed': ('STATUS_POSTPONED', False, 'post', 'adiado'),
    'cancelled': ('STATUS_CANCELED', False, 'post', 'cancelado'),
    'canceled': ('STATUS_CANCELED', False, 'post', 'cancelado'),
    'abandoned': ('STATUS_ABANDONED', False, 'post', 'abandonado'),
    'awarded': ('STATUS_CANCELED', False, 'post', 'decidido fora de campo'),
}

RE_FEM_TIME = re.compile(r'(?:^|\s)\(?(?:w|f|women|ladies|fem|femin\w*|femen\w*|frauen|damen|dames|vrouwen|kvinner|kvinder|damer)\)?$', re.I)
RE_BASE = re.compile(r'(?:^|[\s\-])(?:u-?\d\d|sub-?\d\d|b|ii|iii|jong|reserves?|res\.?|youth|juvenil|primavera|academy|jugend|amateure?)(?:$|[\s\)])', re.I)


def eh_base(nome):
    """Time de base, B ou reserva ("Chelsea U21", "Real Madrid II", "Barcelona B")."""
    return bool(RE_BASE.search(nome or ''))

def inteiro(v):
    try:
        return int(float(v))
    except Exception:
        return None

def numero(v):
    try:
        return float(str(v).replace(',', '.').replace('%', ''))
    except Exception:
        return None

def de_iso(s):
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(UTC)
    except Exception:
        return None

def par(texto):
    """'3 - 1' -> (3, 1)."""
    m = re.match(r'\s*(\d+)\s*[-:]\s*(\d+)', str(texto or ''))
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)

def um(r):
    """A resposta de um jogo só vem dentro de uma lista, de "data" ou solta."""
    if isinstance(r, dict) and 'data' in r:
        r = r['data']
    if isinstance(r, list):
        r = r[0] if r else None
    return r if isinstance(r, dict) else None

def varios(r):
    if isinstance(r, dict):
        r = r.get('data')
    return [x for x in r if isinstance(x, dict)] if isinstance(r, list) else []


def periodo_nba(p, desc, relogio):
    p = inteiro(p)
    if desc == 'half time':
        return 'intervalo'
    if not p:
        return SITUACAO.get(desc, ('', False, '', 'ao vivo'))[3]
    onde = f'{p}º quarto' if p <= 4 else ('prorrogação' if p == 5 else f'{p - 4}ª prorrogação')
    return ('fim do ' if desc == 'end period' and p <= 4 else '') + onde


def marca(jogo):
    """Os dois pontos do jogo da NBA em que vale ler os números dos jogadores: 'intervalo' (dele até o fim do 3º quarto) e
    '4q' (dali em diante). None antes disso, com o jogo acabado e nos outros esportes."""
    if jogo['esp'] != 'nba' or jogo['estado'] != 'in' or jogo['completo']:
        return None
    p, desc = jogo.get('periodo') or 0, jogo.get('desc')
    if p >= 4 or (p == 3 and desc == 'end period'):
        return '4q'
    return 'intervalo' if p == 3 or desc == 'half time' or (p == 2 and desc == 'end period') else None


def normaliza(esp, e, dia, norm):
    """Um jogo da fonte no formato do apurador. None se faltar o essencial. norm: o normalizador de nome do apurador."""
    utc = de_iso(e.get('date'))
    a, b = e.get('homeTeam') or {}, e.get('awayTeam') or {}
    if not utc or not e.get('id') or not (a.get('name') or a.get('displayName')) or not (b.get('name') or b.get('displayName')):
        return None
    est = e.get('state') or {}
    desc = str(est.get('description') or '').strip().lower()
    nome, completo, estado, curto = SITUACAO.get(desc, ('STATUS_SCHEDULED', False, 'pre', ''))
    pl = est.get('score') or {}
    linhas = [[], []]
    if isinstance(pl.get('homeTeam'), list) or isinstance(pl.get('awayTeam'), list):          # NBA: os pontos de cada quarto
        linhas = [[inteiro(x) for x in (pl.get(k) or [])] for k in ('homeTeam', 'awayTeam')]
        linhas = [[x for x in l if x is not None] for l in linhas]
        placar = tuple(sum(l) if l else None for l in linhas)
    else:
        placar = par(pl.get('current'))
    if esp == 'nba':
        if completo:
            nome = 'STATUS_FINAL'
        detalhe = curto if estado != 'in' else periodo_nba(est.get('period'), desc, est.get('clock'))
    else:
        minuto = inteiro(est.get('clock'))
        detalhe = f"{minuto}'" if minuto and desc in ('first half', 'second half', 'extra time', 'in progress') else curto
    times = []
    for i, t in enumerate((a, b)):
        nomes = []
        for k in ('displayName', 'name'):
            if t.get(k) and t[k] not in nomes:
                nomes.append(t[k])
        limpos = [RE_FEM_TIME.sub('', n).strip() or n for n in nomes] if esp == 'futebol' else nomes
        times.append({'id': str(t.get('id') or ('a' if i == 0 else 'b')), 'nomes': nomes, 'vn': sorted({norm(n) for n in limpos} - {''}),
                      'abrev': str(t.get('abbreviation') or '').lower(), 'casa': i == 0, 'placar': placar[i], 'linhas': linhas[i], 'venceu': None})
    liga, pais = e.get('league'), e.get('country') or {}
    liga = liga if isinstance(liga, dict) else {'name': liga}
    fem = esp == 'futebol' and any(RE_FEM_TIME.search(n) for t in times for n in t['nomes'])
    return {'esp': esp, 'id': f"hl{e['id']}", 'ev_id': f"hl{e['id']}", 'fonte': 'hl', 'num': e['id'],
            'liga': ' '.join(str(x) for x in (re.sub(r'\s+', '-', str(liga.get('name') or '').lower()), pais.get('name'), 'women' if fem else '') if x),
            'utc': utc, 'dia_brt': utc.astimezone(BRT).date(), 'dia_espn': dia, 'status': nome, 'completo': completo, 'estado': estado,
            'detalhe': detalhe, 'desc': desc, 'periodo': inteiro(est.get('period')), 'times': times, 'detalhes': [], 'base': esp == 'futebol' and any(eh_base(n) for t in times for n in t['nomes']),
            'pais': pais.get('code'), 'liga_id': liga.get('id')}


# ------------------------------------------------------------------ o fim do jogo de futebol: tempos, ordem dos gols, estatísticas
GOL = ('goal', 'own goal', 'penalty')
EST_FUT = {'corners': 'wonCorners', 'corner kicks': 'wonCorners', 'shots on target': 'shotsOnTarget', 'shots on goal': 'shotsOnTarget',
           'fouls': 'foulsCommitted', 'offsides': 'offsides', 'goalkeeper saves': 'saves', 'saves': 'saves',
           'yellow cards': 'yellowCards', 'red cards': 'redCards', 'total shots': 'totalShots', 'shots': 'totalShots'}

def minuto(t):
    """'45+2' -> (45, 2); "67'" -> (67, 0)."""
    m = re.match(r"\s*(\d+)(?:\s*'?\s*\+\s*(\d+))?", str(t or ''))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None

def gols_em_ordem(eventos):
    """[(minuto, acréscimo), time do evento, gol contra?] na ordem do jogo, sem a disputa de pênaltis (depois dos 120)."""
    out = []
    for n, e in enumerate(eventos or []):
        tipo = str((e or {}).get('type') or '').strip().lower()
        if tipo not in GOL:
            continue
        m = minuto(e.get('time'))
        if not m or m[0] > 120:
            continue
        out.append((m, n, str((e.get('team') or {}).get('id')), tipo == 'own goal'))
    out.sort(key=lambda x: (x[0], x[1]))
    return out

def sem_anulados(gols, eventos):
    """Tira o gol que o VAR anulou, se a fonte deixou os dois na lista."""
    gols = list(gols)
    for e in eventos or []:
        if 'goal cancelled' not in str((e or {}).get('type') or '').lower():
            continue
        m, tid = minuto(e.get('time')), str((e.get('team') or {}).get('id'))
        antes = [g for g in gols if m and g[2] == tid and 0 <= (m[0] + m[1]) - (g[0][0] + g[0][1]) <= 5]
        if antes:
            gols.remove(antes[-1])
    return gols

def conta_gols(eventos, casa, fora, final):
    """Os gols de cada time no 1º e no 2º tempo e o placar corrido, só quando a soma fecha com o placar final.
    O gol contra pode vir com o time que fez ou com o que ganhou o gol: vale o jeito que fecha. Devolve (linhas, parciais) ou (None, None)."""
    if None in final:
        return None, None
    todos = gols_em_ordem(eventos)
    respostas = []
    for gols in (todos, sem_anulados(todos, eventos)):
        for do_autor in (False, True):
            s, meio, corrido = [0, 0], [[0, 0], [0, 0]], []
            ok = True
            for (m, _), _, tid, contra in gols:
                if tid not in (casa, fora):
                    ok = False
                    break
                i = 0 if tid == casa else 1
                if contra and do_autor:
                    i = 1 - i
                s[i] += 1
                if m <= 45:
                    meio[i][0] += 1
                elif m <= 90:
                    meio[i][1] += 1
                corrido.append(tuple(s))
            if ok and tuple(s) == tuple(final) and (meio, corrido) not in respostas:
                respostas.append((meio, corrido))
        if respostas:
            break
    if not respostas:
        return None, None
    linhas = respostas[0][0] if all(r[0] == respostas[0][0] for r in respostas) else None
    corrido = respostas[0][1] if all(r[1] == respostas[0][1] for r in respostas) else None
    return linhas, corrido

def estatisticas(e, casa, fora):
    """{time: {nome que o apurador usa: valor}} do jogo. Cartão que não vem na estatística é contado nos lances."""
    out = {casa: {}, fora: {}}
    for bloco in (e.get('statistics') or []):
        tid = str((bloco.get('team') or {}).get('id'))
        if tid not in out:
            continue
        cru = {str(s.get('displayName') or s.get('name') or '').strip().lower(): numero(s.get('value')) for s in (bloco.get('statistics') or []) if isinstance(s, dict)}
        for k, v in cru.items():
            if v is not None and k in EST_FUT:
                out[tid].setdefault(EST_FUT[k], v)
        if 'totalShots' not in out[tid]:
            partes = [cru.get(k) for k in ('shots on target', 'shots off target', 'blocked shots')]
            if None not in partes:
                out[tid]['totalShots'] = sum(partes)
            elif None not in (cru.get('shots within penalty area'), cru.get('shots outside penalty area')):
                out[tid]['totalShots'] = cru['shots within penalty area'] + cru['shots outside penalty area']
    if out[casa] or out[fora]:                               # tem estatística do jogo: o cartão que faltou está nos lances
        for nome, tipo in (('yellowCards', 'yellow card'), ('redCards', 'red card')):
            for tid in out:
                if nome not in out[tid]:
                    out[tid][nome] = float(sum(1 for x in (e.get('events') or []) if str(x.get('type') or '').strip().lower() == tipo
                                               and str((x.get('team') or {}).get('id')) == tid))
    return out

BOX_FUT = {'goalsScored': 'totalGoals', 'assists': 'goalAssists', 'shotsTotal': 'totalShots', 'shotsOnTarget': 'shotsOnTarget',
           'fouledOthers': 'foulsCommitted', 'fouledByOthers': 'foulsSuffered', 'goalsSaved': 'saves'}
BOX_NBA = {'total points scored': 'points', 'total rebounds': 'rebounds', 'total assists': 'assists', 'total steals': 'steals',
           'total blocks': 'blocks', 'total turnovers': 'turnovers'}

def jogadores_futebol(r):
    out = []
    for bloco in varios(r) or ([um(r)] if um(r) else []):
        tid = str((bloco.get('team') or {}).get('id'))
        for p in (bloco.get('players') or []):
            est = p.get('statistics') or {}
            if isinstance(est, list):
                est = {s.get('name'): s.get('value') for s in est if isinstance(s, dict)}
            stats = {novo: numero(est.get(k)) for k, novo in BOX_FUT.items() if numero(est.get(k)) is not None}
            minutos = numero(p.get('minutesPlayed'))
            jogou = bool(minutos) or p.get('isSubstitute') is False
            out.append({'time': tid, 'grupo': 'futebol', 'nomes': [n for n in dict.fromkeys((p.get('fullName'), p.get('name'))) if n],
                        'fora': not jogou, 'stats': stats, 'tem_stats': bool(stats)})
    return out

def jogadores_nba(r):
    out = []
    for bloco in varios(r) or ([um(r)] if um(r) else []):
        tid = str((bloco.get('team') or {}).get('id'))
        for p in (bloco.get('boxScores') or bloco.get('players') or []):
            quem = p.get('player') or p
            cru = {str(s.get('name') or '').strip().lower(): s.get('value') for s in (p.get('statistics') or []) if isinstance(s, dict)}
            stats = {novo: cru[k] for k, novo in BOX_NBA.items() if cru.get(k) is not None}
            if cru.get('successful 3pt field goals') is not None:
                stats['threePointFieldGoalsMade-threePointFieldGoalsAttempted'] = f"{inteiro(cru['successful 3pt field goals'])}-{inteiro(cru.get('total 3pt field goals')) or 0}"
            minutos = cru.get('total minutes played')
            parado = minutos is not None and not any(c in '123456789' for c in str(minutos))
            out.append({'time': tid, 'grupo': '', 'nomes': [n for n in (quem.get('fullName'), quem.get('name')) if n], 'fora': parado or not stats, 'stats': stats})
    return out

def box_fecha(jogadores, times):
    """A soma dos pontos dos jogadores bate com o placar? Logo que o jogo acaba, o último quarto pode ainda não estar na conta."""
    for t in times:
        soma = sum(numero(j['stats'].get('points')) or 0 for j in jogadores if j['time'] == t['id'])
        if t['placar'] is None or soma != t['placar']:
            return False
    return True


# ------------------------------------------------------------------ o cliente, com a cota
class Highlightly:
    def __init__(self, chave, norm, log=print, agora=None, sessao=None, dorme=time.sleep):
        self.chave, self.norm, self.log, self.dorme = chave, norm, log, dorme
        self.agora = agora or (lambda: datetime.now(UTC))
        self.ses = sessao or requests.Session()
        self.trava = threading.RLock()
        self.cota = {e: {'limite': None, 'resta': None, 'visto': None, 'pedidos': 0, 'outros': 0, 'ate': None, 'espera': 0, 'desde': None, 'motivo': ''} for e in HOST}
        self.dias = {}          # (esp, dia) -> {'ids', 'proximo', 'inteira', 'paises', 'ligas', 'quando'}
        self.jogos = {}         # (esp, id) -> jogo no formato do apurador; é atualizado no lugar
        self.resumos = {}       # (esp, id) -> {'dados', 'quando', 'vezes', 'box', 'box_quando', 'box_vezes'}
        self.lances = {}        # (esp, id) -> resposta completa do jogo, quando ela já veio com o jogo acabado
        self.alvos = {e: [] for e in HOST}      # os jogos que cada esporte acompanha, da última vez (pra dividir a cota)
        self.com_jogador = set()                # os jogos da NBA com aposta de jogador em aberto (quem diz é o apurador)
        self.parciais = {}      # (esp, id) -> {'box', 'onde', 'quando', 'marcas'}: os números dos jogadores com o jogo andando
        self.le_parciais = False                # a cota dá pra ler os parciais?
        self.junta = None       # a cota é uma só pros dois esportes? None = ainda não deu pra saber
        self.amostra = None     # no ensaio: função que recebe (nome, resposta crua)

    # ---- a cota
    def virada(self, agora=None):
        """Quando a cota do dia renova: a fonte diz só "por dia"; vale a meia-noite UTC (21h de Brasília)."""
        agora = agora or self.agora()
        return datetime(agora.year, agora.month, agora.day, tzinfo=UTC) + timedelta(days=1)

    def resta(self, esp):
        def de(c):
            if c['resta'] is None or (c['visto'] and self.virada(c['visto']) <= self.agora()):
                return c['limite'] or COTA_PADRAO
            return c['resta']
        return min(de(c) for c in self.cota.values()) if self.junta else de(self.cota[esp])

    def _cota(self, esp, cab):
        c, agora = self.cota[esp], self.agora()
        lim, resta = inteiro(cab.get('x-ratelimit-requests-limit')), inteiro(cab.get('x-ratelimit-requests-remaining'))
        if resta is not None and c['resta'] is not None and c['outros'] and resta < c['resta']:
            junta = c['resta'] - resta > c['outros']        # caiu mais que o meu pedido: o outro esporte gasta da mesma cota
            if junta != self.junta:
                self.junta = junta
                self.log('highlightly: a cota é ' + ('uma só pros dois esportes' if junta else 'de cada esporte, separada'))
        c['outros'] = 0
        for o in self.cota:
            if o != esp:
                self.cota[o]['outros'] += 1
        if resta is None:                                   # sem o cabeçalho: conta por aqui
            resta = max(0, self.resta(esp) - 1)
        elif c['resta'] is not None and resta > c['resta'] + 1:
            self.log(f"highlightly {esp}: a cota renovou ({c['resta']} -> {resta}), vista às {agora.astimezone(BRT).strftime('%d/%m %H:%M')}")
        elif c['resta'] is None:
            self.log(f'highlightly {esp}: restam {resta} de {lim} consultas hoje')
        c.update(limite=lim or c['limite'], resta=resta, visto=agora)

    def fora(self, esp):
        """Desde quando a fonte não responde pra este esporte; None se está respondendo."""
        return self.cota[esp]['desde']

    def recado(self, esp):
        """Por que o placar deste esporte parou, em uma frase."""
        if self.cota[esp]['motivo'] == ACABOU:
            return f"{ACABOU}; volta sozinho às {self.virada().astimezone(BRT).strftime('%Hh')}"
        return 'a fonte não está respondendo ao robô; volta sozinho quando ela responder'

    def em_pausa(self, esp):
        ate = self.cota[esp]['ate']
        return bool(ate) and self.agora() < ate

    def _falhou(self, esp, motivo, recusou):
        c, agora = self.cota[esp], self.agora()
        c['espera'] = 60 if recusou else min(30, max(5, c['espera'] * 2))
        if motivo == ACABOU:                                # espera a renovação, conferindo de hora em hora
            c['ate'] = min(self.virada(agora) + timedelta(minutes=2), agora + timedelta(minutes=60))
        else:
            c['ate'] = agora + timedelta(minutes=c['espera'])
        if not c['desde']:
            c['desde'] = agora
            self.log(f"PLACAR FORA: a Highlightly não respondeu pra {esp} ({motivo}); pergunto de novo às {c['ate'].astimezone(BRT).strftime('%H:%M')}")
        c['motivo'] = motivo

    def pede(self, esp, caminho, params=None, nome=None):
        """Um pedido. Devolve a resposta, ou None (sem o dado, recusa, queda ou em pausa)."""
        with self.trava:
            if self.em_pausa(esp):
                return None
            c, motivo = self.cota[esp], ''
            for tent in range(2):
                try:
                    r = self.ses.get(HOST[esp] + caminho, params=params or {}, headers={'x-rapidapi-key': self.chave}, timeout=30)
                    c['pedidos'] += 1
                    self._cota(esp, r.headers or {})
                    if r.status_code == 200:
                        dados = r.json()
                        if c['desde']:
                            self.log(f"PLACAR VOLTOU: a Highlightly respondeu de novo pra {esp}")
                        c.update(ate=None, espera=0, desde=None, motivo='')
                        if self.amostra and nome:
                            self.amostra(nome, dados)
                        return dados
                    motivo = f'HTTP {r.status_code}'
                    if r.status_code in (400, 404):         # respondeu: só não tem esse dado
                        if r.status_code == 400:
                            self.log(f'highlightly {esp}: pedido recusado ({caminho}): {self._porque(r)}')
                        return None
                    if r.status_code in (401, 403, 429):
                        motivo_log = self._porque(r)
                        if motivo_log and not c['desde']:
                            self.log(f'highlightly {esp}: {motivo} · {motivo_log}')
                        if r.status_code == 429 and (c['resta'] or 0) > 0:      # ainda tem cota: foi rápido demais
                            motivo = 'pedidos rápidos demais'
                            self.dorme(8)
                            continue
                        if r.status_code == 429:
                            motivo = ACABOU
                        break
                except Exception as e:
                    motivo = type(e).__name__
                self.dorme(1.5 * (tent + 1))
            self._falhou(esp, motivo or 'sem resposta', motivo in ('HTTP 401', 'HTTP 403'))
            return None

    def _porque(self, r):
        """O recado da fonte, sem a chave."""
        try:
            j = r.json()
            return str(j.get('message') or j.get('error') or '')[:160].replace(self.chave or '\0', '***')
        except Exception:
            return ''

    # ---- a lista do dia
    def tem(self, esp, dia):
        return bool((self.dias.get((esp, dia)) or {}).get('inteira'))

    def _guarda(self, esp, e, dia):
        n = normaliza(esp, e, dia, self.norm)
        if not n:
            return None
        agora = self.agora()
        j = self.jogos.get((esp, n['id']))
        n['visto'], n['fim_visto'] = agora, (j or {}).get('fim_visto')
        if n['completo'] and not n['fim_visto']:            # acabou agora, ou já tinha acabado quando o robô chegou
            n['fim_visto'] = agora if j else min(agora, n['utc'] + timedelta(minutes=DUR[esp] + 20))
        if j is None:
            self.jogos[(esp, n['id'])] = j = n
        else:
            n['dia_espn'] = j['dia_espn']
            j.update(n)
        return j

    def lista(self, esp, dia):
        """Todos os jogos do dia, lidos uma vez só. None se não deu pra ler inteira (continua de onde parou na próxima)."""
        with self.trava:
            k = (esp, dia)
            d = self.dias.setdefault(k, {'ids': [], 'proximo': 0, 'inteira': False, 'paises': Counter(), 'ligas': Counter(), 'quando': None})
            while not d['inteira']:
                params = {'date': dia.isoformat(), 'timezone': FUSO[esp], 'limit': PAGINA, 'offset': d['proximo']}
                if esp == 'nba':
                    params['league'] = 'NBA'
                r = self.pede(esp, '/matches', params, nome=f'lista {esp}')
                if r is None:
                    return None
                pag = varios(r)
                for e in pag:
                    j = self._guarda(esp, e, dia)
                    if j and j['id'] not in d['ids']:
                        d['ids'].append(j['id'])
                        d['paises'][j['pais']] += 1
                        d['ligas'][j['liga_id']] += 1
                total = inteiro(((r.get('pagination') if isinstance(r, dict) else None) or {}).get('totalCount'))
                d['proximo'] += PAGINA
                self.dorme(0.3)
                if len(pag) < PAGINA or (total is not None and d['proximo'] >= total) or d['proximo'] >= PAGINA * PAGINAS_MAX:
                    d.update(inteira=True, quando=self.agora())
                    self.log(f"highlightly {esp}: lista de {dia.strftime('%d/%m')} com {len(d['ids'])} jogos; restam {self.resta(esp)} consultas")
            self._limpa()
            return [self.jogos[(esp, i)] for i in d['ids']]

    def _limpa(self):
        velho = self.agora().astimezone(BRT).date() - timedelta(days=4)
        for k in [k for k in self.dias if k[1] < velho]:
            for i in self.dias.pop(k)['ids']:
                for onde in (self.jogos, self.resumos, self.lances, self.parciais):
                    onde.pop((k[0], i), None)

    def jogo(self, esp, i):
        return self.jogos.get((esp, str(i)))

    # ---- os jogos com aposta, ao vivo
    def cobre(self, esp, alvos):
        """A menor lista de pedidos que relê estes jogos: [(caminho, params, ids, dia)]. NBA: a rodada inteira num pedido.
        Futebol: os do mesmo país (ou liga) num pedido só, quando cabem numa página; jogo sozinho vai pelo número,
        que traz os gols e as estatísticas junto."""
        pedidos, por_dia = [], {}
        for j in alvos:
            por_dia.setdefault(j['dia_espn'], {})[j['id']] = j
        for dia, js in por_dia.items():
            base = {'date': dia.isoformat(), 'timezone': FUSO[esp], 'limit': PAGINA}
            if esp == 'nba':
                pedidos.append(('/matches', dict(base, league='NBA'), set(js), dia))
                continue
            d, falta = self.dias.get((esp, dia)) or {'paises': {}, 'ligas': {}}, set(js)
            while falta:
                grupos = {}
                for i in falta:
                    for chave, valor, conta in (('countryCode', js[i]['pais'], d['paises']), ('leagueId', js[i]['liga_id'], d['ligas'])):
                        if valor and 0 < conta.get(valor, 0) <= PAGINA:
                            grupos.setdefault((chave, valor), set()).add(i)
                chave, ids = max(grupos.items(), key=lambda g: (len(g[1]), g[0][0] == 'leagueId', str(g[0][1])), default=(None, set()))
                if len(ids) < 2:
                    pedidos += [(f"/matches/{js[i]['num']}", {}, {i}, dia) for i in sorted(falta)]
                    break
                pedidos.append(('/matches', dict(base, **{chave[0]: chave[1]}), ids, dia))
                falta -= ids
        return pedidos

    def vivos(self, esp, jogos, agora):
        """Dos jogos com aposta, os que devem estar rolando agora. O que passou muito da hora (não começou, ou não acaba nunca)
        é relido só de vez em quando, até 8 horas depois do começo."""
        out = []
        for j in jogos:
            ha = agora - j['utc']
            if j['completo'] or j['estado'] == 'post' or not (timedelta(minutes=2) <= ha <= timedelta(hours=8)):
                continue
            parado = ha > timedelta(minutes=DUR[esp] + 150) or (j['estado'] == 'pre' and ha > timedelta(minutes=60))
            if not parado or agora - j['visto'] >= timedelta(minutes=PASSO_MAX):
                out.append(j)
        return out

    def passo(self, esp, jogos):
        """Minutos entre uma leitura e outra dos jogos ao vivo, pra cota durar até o último jogo antes de ela renovar."""
        agora = self.agora()
        self.alvos[esp] = jogos
        abertos = {e: [j for j in js if not j['completo'] and j['estado'] != 'post' and agora - j['utc'] < timedelta(hours=5)]
                   for e, js in self.alvos.items() if e == esp or self.junta}
        abertos = {e: js for e, js in abertos.items() if js}
        if esp not in abertos:
            return PASSO_MIN
        fim = min(self.virada(agora), max(j['utc'] + timedelta(minutes=DUR[e] + 15) for e, js in abertos.items() for j in js))
        livre = self.resta(esp) - sum(len(js) for js in abertos.values()) - 3          # guarda uma leitura pro fim de cada jogo e uma folga
        parciais = sum(self.faltam_parciais(j) for j in abertos.get('nba') or [])
        custo, t = 0, agora
        while t <= fim:
            for e, js in abertos.items():
                roda = [j for j in js if j['utc'] <= t <= j['utc'] + timedelta(minutes=DUR[e] + 10)]
                custo += len(self.cobre(e, roda)) if roda else 0
            t += timedelta(minutes=5)
        def minutos(livre):
            return PASSO_MAX if livre <= 0 else max(PASSO_MIN, min(PASSO_MAX, custo * 5 / livre))
        if 'nba' in abertos:                    # os números dos jogadores no meio do jogo só entram se o placar não ficar lento
            self.le_parciais = minutos(livre - parciais) <= PASSO_PARCIAL
        return minutos(livre - (parciais if self.le_parciais else 0))

    def acompanha(self, esp, jogos):
        """Relê os jogos com aposta que estão rolando, se já passou o passo. Devolve quantos pedidos fez."""
        with self.trava:
            agora = self.agora()
            roda = self.vivos(esp, jogos, agora)
            if not roda or self.em_pausa(esp):
                return 0
            passo = self.passo(esp, jogos)
            if max((agora - j['visto']).total_seconds() for j in roda) < passo * 60 - 20:
                return 0
            return self.rele(esp, roda)

    def rele(self, esp, alvos):
        feitos = 0
        for caminho, params, ids, dia in self.cobre(esp, alvos):
            r = self.pede(esp, caminho, params, nome='jogo futebol' if caminho != '/matches' else None)
            feitos += 1
            if r is None and self.em_pausa(esp):
                break
            for e in (varios(r) if caminho == '/matches' else [um(r)]):
                if not e:
                    continue
                j = self._guarda(esp, e, dia)
                if j and caminho != '/matches' and j['completo']:
                    self.lances[(esp, j['id'])] = e
            for i in ids:                                   # o que não veio na resposta conta como visto: não insiste na mesma hora
                self.jogos[(esp, i)]['visto'] = self.agora()
        return feitos

    # ---- os números dos jogadores com o jogo andando
    def faltam_parciais(self, jogo):
        """Quantas leituras dos jogadores este jogo ainda vai pedir antes do fim."""
        if jogo['completo'] or jogo['id'] not in self.com_jogador:
            return 0
        return 2 - len((self.parciais.get((jogo['esp'], jogo['id'])) or {}).get('marcas') or ())

    def parcial(self, jogo):
        """Os números dos jogadores com o jogo andando: um pedido no intervalo e outro no 4º quarto, se a cota der. Devolve o
        último que leu ({'box', 'onde', 'quando'}), que segue valendo até o próximo, ou None."""
        k, m = (jogo['esp'], jogo['id']), marca(jogo)
        with self.trava:
            g = self.parciais.get(k)
            if (m and m not in (g or {}).get('marcas', ()) and jogo['id'] in self.com_jogador and self.le_parciais
                    and not self.em_pausa(jogo['esp'])):
                g = self.parciais.setdefault(k, {'box': [], 'onde': '', 'quando': None, 'marcas': set()})
                g['marcas'].update(('intervalo', '4q') if m == '4q' else (m,))
                r = self.pede(jogo['esp'], f"/box-score/{jogo['num']}", nome='jogadores com o jogo andando')
                box = jogadores_nba(r) if r is not None else []
                if any(not x['fora'] for x in box):
                    g.update(box=box, onde=jogo['detalhe'], quando=self.agora())
                self.dorme(0.3)
            return g if g and g['box'] else None

    # ---- o fim do jogo
    def box_final(self, jogo):
        """Os jogadores do jogo acabado, do que a apuração já leu e fechou. Não pede nada."""
        g = self.resumos.get((jogo['esp'], jogo['id'])) or {}
        return g.get('box') or [] if g.get('box_ok') else []

    def assentou(self, jogo):
        """Já deu tempo de a fonte fechar as estatísticas do jogo que acabou?"""
        return jogo['completo'] and self.agora() >= (jogo.get('fim_visto') or jogo['utc']) + timedelta(minutes=ASSENTA[jogo['esp']])

    def resumo(self, jogo, jogadores=False):
        """O que a apuração usa do jogo acabado, no formato do apurador. None se ainda não dá pra saber.
        Futebol: os tempos, a ordem dos gols e as estatísticas num pedido; os jogadores noutro, só quando a aposta é de jogador.
        Pede uma vez, depois que a fonte fechou os números; o que veio faltando é pedido de novo, até 4 vezes."""
        esp, k = jogo['esp'], (jogo['esp'], jogo['id'])
        with self.trava:
            agora = self.agora()
            g = self.resumos.setdefault(k, {'dados': None, 'quando': None, 'vezes': 0, 'box': [], 'box_quando': None, 'box_vezes': 0, 'box_ok': False})
            if not self.assentou(jogo):
                e = self.lances.get(k)                      # o jogo sozinho já veio inteiro com o apito: os gols valem, a estatística ainda não
                return dict(self._resumo_futebol(jogo, e), times={}, jogadores=[], fonte_box='highlightly') if e and esp == 'futebol' and not jogadores else None

            def vez(quando, vezes):
                return quando is None or (agora - quando >= RELE[esp] and vezes < TENTATIVAS)

            if esp == 'futebol' and not jogadores:
                d = g['dados']
                if (not d or not d['linhas'] or not any(d['times'].values())) and vez(g['quando'], g['vezes']):
                    e = um(self.pede(esp, f"/matches/{jogo['num']}", nome='jogo futebol'))
                    if e is None and self.em_pausa(esp):
                        return None
                    if e:
                        self._guarda(esp, e, jogo['dia_espn'])
                        g['dados'] = self._resumo_futebol(jogo, e)
                    g.update(quando=agora, vezes=g['vezes'] + 1)
            elif not g['box_ok'] and vez(g['box_quando'], g['box_vezes']):
                r = self.pede(esp, f"/box-score/{jogo['num']}", nome=f'jogadores {esp}')
                if r is None and self.em_pausa(esp):
                    return None
                box = (jogadores_futebol if esp == 'futebol' else jogadores_nba)(r) if r is not None else []
                g.update(box=box or g['box'], box_quando=agora, box_vezes=g['box_vezes'] + 1)
                g['box_ok'] = bool(box) and (esp != 'nba' or box_fecha(box, jogo['times']))
            d = g['dados'] or {'times': {}, 'linhas': {}, 'parciais': []}
            box = g['box']
            if esp == 'nba' and not g['box_ok'] and g['box_vezes'] < TENTATIVAS:
                box = []                                    # a soma dos pontos ainda não fecha com o placar: espera a fonte completar
            return {'times': d['times'], 'jogadores': box, 'linhas': d['linhas'], 'fonte_box': 'highlightly', 'parciais': d['parciais']}

    def _resumo_futebol(self, jogo, e):
        casa, fora = jogo['times'][0]['id'], jogo['times'][1]['id']
        meio, corrido = conta_gols(e.get('events'), casa, fora, (jogo['times'][0]['placar'], jogo['times'][1]['placar']))
        return {'times': estatisticas(e, casa, fora), 'linhas': {casa: meio[0], fora: meio[1]} if meio else {}, 'parciais': corrido or []}

    def situacao(self):
        """Uma linha pro log do ciclo: quanto resta de cada cota."""
        return ('cota única · ' if self.junta else '') + ' · '.join(f"{e} {self.resta(e)}/{self.cota[e]['limite'] or COTA_PADRAO}" + (f" (fora: {self.cota[e]['motivo']})" if self.cota[e]['desde'] else '') for e in HOST)
