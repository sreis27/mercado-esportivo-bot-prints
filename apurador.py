"""Apurador: acompanha as apostas e propõe o resultado (green/red) quando o jogo termina.

Roda sozinho, em ciclos. Para cada aposta do período: lê o texto e monta a ficha (modelo), acha o jogo numa
fonte pública de placar e, quando o jogo acaba, apura pela regra do mercado.

EM SOMBRA: o robô escreve nas tabelas dele (`apuracoes`, `apuracao_avisos`, `apuracao_divergencias`) e manda os avisos
no grupo. Não marca resultado nem apaga aposta. Em `apostas` faz uma coisa só, pedida pelo Samuel em 15/11: múltipla com
jogos em dias diferentes fica no dia do 1º jogo; se as pernas que já acabaram não perderam, ela passa pro dia do jogo
seguinte (fica no histórico da aposta como "Robô"; AP_MULTIPLA_DATA=desligado desliga).
Na dúvida, não propõe; e quando propõe com ressalva, diz qual.

O placar vem da ESPN e, com ela fora, da Highlightly (highlightly.py), só no futebol e na NBA e só das apostas em aberto.
"""
import os, re, sys, copy, json, math, time, hashlib, contextlib, unicodedata, threading, traceback, concurrent.futures as cf
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
import requests
import highlightly

SB_URL = 'https://yfdrifvhsiumdxgypkjm.supabase.co'
SB_KEY = os.environ.get('SUPABASE_KEY', '')
MODELO = os.environ.get('MODELO_FICHA', 'claude-sonnet-5-5')
CICLO = int(os.environ.get('AP_CICLO', '300') or 300)          # segundos entre um ciclo e outro
ATRAS = int(os.environ.get('AP_DIAS_ATRAS', '4') or 4)         # olha apostas com data de até N dias atrás
FRENTE = 2                                                     # e até 2 dias à frente
LOTE = 12                                                      # apostas por chamada ao modelo
MAX_FICHAS = 120                                               # fichas novas por ciclo, no máximo
BRT = timezone(timedelta(hours=-3))
ESPN = 'https://site.api.espn.com/apis/site/v2/sports'
CAM = {'futebol': 'soccer/all', 'nba': 'basketball/nba', 'nhl': 'hockey/nhl', 'nfl': 'football/nfl', 'mma': 'mma/ufc'}
ROTULO = {'Futebol': 'futebol', 'Futebol Feminino': 'futebol', 'NBA': 'nba', 'NHL': 'nhl', 'NFL': 'nfl',
          'MMA': 'mma', 'UFC': 'mma', '(sem esporte)': None, 'Múltiplos': None}     # Múltiplos: a ficha diz o esporte de cada perna
PULAR = {'015db6d4-9953-40c7-b29a-96b43a49f198'}               # aposta consolidada: o robô não olha
MULTIPLA_DATA = os.environ.get('AP_MULTIPLA_DATA', 'ligado').strip().lower() != 'desligado'   # muda a data da múltipla que segue viva
ROBO = 'Robô'                                                  # nome do robô no histórico das apostas
USO = {'ficha': [0, 0, 0, 0, 0], 'casa': [0, 0, 0, 0, 0]}      # entrada nova, saída, chamadas, cache lido, cache escrito
N_REQ = [0]
# a segunda fonte de placar: desligado | ensaio (o robô inteiro com ela, só no log: não grava e não manda nada) | ligado
HL_MODO = os.environ.get('HIGHLIGHTLY_MODO', 'ensaio').strip().lower()
ENSAIANDO = [False]                                            # True enquanto roda o ensaio da segunda fonte
MUDO = [0]                                                     # leituras de placar que nenhuma fonte respondeu


def agora_utc():
    return datetime.now(timezone.utc)

def log(*a):
    print(*(('ENSAIO HL |',) if ENSAIANDO[0] else ()), *a, flush=True)

def iso(d):
    return d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ') if d else None

def de_iso(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


# ------------------------------------------------------------------ texto
def sem_acento(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(s or '')) if not unicodedata.combining(c))

RUIDO = set('fc cf sc ac afc cfc cd ud sd ca rc rcd sk fk bk if ik sv ssc as us ss club clube de da do del la el los las the'.split())

def norm(s):
    s = sem_acento(s).lower().replace('&', ' and ')
    s = re.sub(r'[\(\[][^\)\]]{0,5}[\)\]]', ' ', s)      # (F), [W], (w), (Fem)
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return ' '.join(t for t in s.split() if t not in RUIDO and len(t) > 1 and not t.isdigit())

def sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    r = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    if ta <= tb or tb <= ta:
        r = max(r, 0.86 + 0.1 * min(len(ta), len(tb)) / max(len(ta), len(tb)))
    return r

SUFIXO = {'jr', 'sr', 'ii', 'iii', 'iv'}

def norm_p(s):
    s = re.sub(r'[^a-z ]+', ' ', sem_acento(s).lower().replace('-', ' '))
    return ' '.join(t for t in s.split() if t not in SUFIXO)

def sim_p(a, b):
    """Nome de jogador: só casa por regra clara (igual, inicial + sobrenome, apelido que é começo do nome, só o sobrenome)."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = a.split(), b.split()
    if ta[-1] == tb[-1]:
        if len(ta) == 1 or len(tb) == 1:
            return 0.87
        if ta[0][0] == tb[0][0] and (len(ta[0]) == 1 or len(tb[0]) == 1):
            return 0.9
        if len(ta[0]) >= 3 and len(tb[0]) >= 3 and (ta[0].startswith(tb[0]) or tb[0].startswith(ta[0])):
            return 0.88
    return min(SequenceMatcher(None, a, b).ratio(), 0.85)

def num(v):
    try:
        return float(str(v).replace(',', '.'))
    except Exception:
        return None


# ------------------------------------------------------------------ modelo
def cliente():
    import anthropic
    return anthropic.Anthropic(api_key=os.environ.get('ANTHROPIC_KEY', ''))

def pergunta(cli, sistema, conteudo, max_tokens, uso):
    resp = cli.messages.create(
        model=MODELO, max_tokens=max_tokens,
        extra_body={'thinking': {'type': 'between_tools'}},      # sem pensar (mesma opção do bot dos prints)
        system=[{'type': 'text', 'text': sistema, 'cache_control': {'type': 'ephemeral'}}],
        messages=[{'role': 'user', 'content': conteudo}])
    u = getattr(resp, 'usage', None)
    if u is not None:
        USO[uso][0] += getattr(u, 'input_tokens', 0) or 0
        USO[uso][1] += getattr(u, 'output_tokens', 0) or 0
        USO[uso][3] += getattr(u, 'cache_read_input_tokens', 0) or 0
        USO[uso][4] += getattr(u, 'cache_creation_input_tokens', 0) or 0
    USO[uso][2] += 1
    return ''.join(getattr(b, 'text', '') or '' for b in (getattr(resp, 'content', None) or [])
                   if getattr(b, 'type', '') == 'text')

def so_json(txt):
    i, f = txt.find('['), txt.rfind(']')
    if i < 0 or f < 0:
        raise ValueError('sem array na resposta: ' + txt[:120])
    return json.loads(txt[i:f + 1])

SISTEMA_FICHA = """Você lê registros de apostas esportivas (texto livre, em português do Brasil) e devolve, para cada um, uma ficha estruturada que um programa vai usar para apurar o resultado sozinho. Precisão vale mais que cobertura: se a leitura não for segura, diga em "duvida".

ENTRADA: um array JSON; cada item é {"i","esporte","tipo","mercado","evento","entrada"}.
- "evento": normalmente "Time A x Time B" (o primeiro é o lado "a", o segundo o lado "b"). Pode vir abreviado ("Cavs x Hornets"), cortado com "...", ou ser só "Dupla", "Tripla", "Múltipla" quando as pernas são de jogos diferentes.
- "entrada": a seleção. Em múltiplas de jogos diferentes as pernas vêm separadas por " + ". Em "Criar aposta" (várias seleções do mesmo jogo) vêm separadas por vírgula.
- "mercado" e "tipo" ajudam, mas podem estar vazios ou errados; o texto da entrada manda.

SAÍDA: só um array JSON, um objeto por aposta, na mesma ordem, sem texto antes ou depois:
{"i": <i>, "pernas": [<perna>, ...], "duvida": "<vazio se a leitura é segura; senão, em poucas palavras, o que ficou ambíguo>"}

Cada perna (omita as chaves que não se aplicam):
- "esp": "futebol" | "nba" | "nhl" | "nfl" | "mma" | "outro". Basquete que não é NBA, hóquei que não é NHL, e-sports, tênis, vôlei, handebol etc. = "outro" (nesse caso a perna é só {"esp":"outro"}).
- "fem": true se for futebol feminino (marcas como (F), [W], (w), (Fem), "Feminino").
- "a", "b": os dois lados do jogo, na ordem do evento, com o nome em inglês do jeito que um site internacional de placar escreve (ex.: "Sevilha"→"Sevilla", "Inter de Milão"→"Internazionale", "Colônia"→"FC Cologne", "Cavs"→"Cleveland Cavaliers", "PSG"→"Paris Saint-Germain"). Tire marcas de feminino do nome. Se a perna só cita um time (múltipla de jogos diferentes), ponha esse time em "a" e não mande "b". Se a perna é de jogador e o evento não diz o jogo, não mande "a" nem "b".
- "tipo":
  "1x2" = resultado no tempo regulamentar (lado "a", "b" ou "empate"). No futebol, "ML", "Resultado Final", "Vencedor", "Moneyline" de um time é "1x2".
  "vencedor" = quem ganha contando prorrogação (ML de NBA, NHL, NFL; luta de MMA). Lado "a" ou "b".
  "empate_anula" = lado "a" ou "b"; empate devolve.
  "dupla_chance" = lado "a_ou_empate", "b_ou_empate" ou "a_ou_b".
  "handicap" = lado "a" ou "b" e "linha" com sinal, do ponto de vista do lado apostado (ex.: -1.5, 0, 0.25, 3.5). Duas linhas juntas ("-1.5, -2.0") viram a média (-1.75).
  "total" = mais/menos de uma contagem: lado "over" ou "under", "linha", "met" e, se for de um time só, "time": "a" ou "b".
  "ambos_marcam" = lado "sim" ou "nao".
  "jogador" = estatística de um jogador: "jog" (nome completo), "met", lado "over" ou "under", "linha". Marcar a qualquer momento = met "gols", over, linha 0.5.
  "outro" = qualquer mercado que não cabe acima (método de vitória, placar exato, intervalo/final, primeiro a marcar, etc.).
- "met": o que se conta. Use: "gols", "pontos", "cartoes", "escanteios", "chutes", "chutes_no_gol", "faltas", "impedimentos", "rebotes", "assistencias", "triplos", "roubos", "tocos", "turnovers", "duplo_duplo", "triplo_duplo", "recepcoes", "jardas_recebidas", "jardas_corridas", "jardas_passe", "defesas". Soma de estatísticas numa linha só: junte com "+", ex.: "pontos+rebotes+assistencias". Se não estiver na lista, escreva um nome curto. Em handicap e total, se omitido vale gols (futebol, hóquei) ou pontos (NBA, NFL).
- "per": "jogo" (padrão, pode omitir) | "1t" | "2t" (tempo ou metade) | "q1".."q4" (quarto) | "1p".."3p" (período do hóquei).
- "regra": "pa" quando a entrada diz "com PA", "(com PA)", "pagamento antecipado", "2 gols de vantagem" ou parecido; "sem_pa" quando diz "sem PA" ou "(sem PA)" (o dono avisa que a casa não paga antecipado). PA aqui é sempre pagamento antecipado, nunca conta ou nome. Sem nada disso, omita "regra".

CONVENÇÕES DO TEXTO
- "Over", "Mais de", "Acima", "X+" e "+X" antes de uma estatística ("+6.5 Assistências", "12.5+ Pontos") = over. "Under", "Menos de", "Abaixo" e "-X" antes de uma estatística ("-9.5 Pontos") = under.
- Em handicap, o número depois do time é a linha dele: "Time -1", "Time (+3.5)"; "Time (3.5)" = +3.5. "1", "H1", "Casa" = lado "a"; "2", "H2", "Fora" = lado "b". "H1 (0)" = handicap do lado "a", linha 0.
- "Jogador Acima 10.5 Pontos, Acima 3.5 Rebotes, Acima 1.5 Assistências" são TRÊS pernas (cada estatística tem a sua linha; a palavra "Acima" pode aparecer só na primeira). "Jogador +19.5 Pontos, Rebotes e Assistências" ou "Acima 43.5 Pontos + Assistências + Rebotes" é UMA perna com a soma.
- "X+" com número inteiro ("15+ Pontos", "10+ Rebotes", "4+") é X ou mais: over com a linha X menos meio (15+ = 14.5, 10+ = 9.5). É assim em toda casa: isso não é dúvida.
- "Duplo Duplo", "Double Double", "Triplo Duplo" ou "Triple Double" é perna de jogador: met "duplo_duplo" ou "triplo_duplo", lado "over", linha 0.5. Sem nome na seleção, é o jogador da seleção anterior. Também não é dúvida.
- Vírgula decimal vale como ponto ("6,5" = 6.5).
- "Time (Half-Time)", "Time HT", "Time 1º tempo", "Time (Intervalo)" = "1x2" com "per":"1t" (o time vence o 1º tempo). Não é "outro".
- Se a entrada cita um time e um total ("Kilmarnock Over 0.5" no mercado Gols), é total daquele time.
- Mercado diz handicap mas a entrada não tem linha nenhuma (só o nome do time, ou "Time com PA"): leia como "1x2" e explique em "duvida".
- Não use o que você lembra de elenco: jogador troca de time. Não ponha dúvida por achar que o jogador não é de nenhum dos times do evento.
- O "esporte" informado pode estar errado. Se os times não combinam com ele (ex.: clubes de basquete da Euroliga ou do NBB marcados como Futebol), use o esporte certo e explique em "duvida".
- Em luta, se a perna cita só um lutador, ponha esse lutador em "a".

EXEMPLOS
Entrada:
[{"i":1,"esporte":"Futebol","tipo":"Simples","mercado":"Resultado Final","evento":"Cuiaba x Juventude","entrada":"Juventude"},
 {"i":2,"esporte":"Futebol","tipo":"Simples","mercado":"Gols","evento":"Atalanta x Lecce","entrada":"Over 3.75"},
 {"i":3,"esporte":"Futebol","tipo":"Simples","mercado":"Gols","evento":"Celtic x Kilmarnock","entrada":"Kilmarnock Over 0.5"},
 {"i":4,"esporte":"Futebol","tipo":"Simples","mercado":"Handicap Asiático","evento":"Rosenborg x IK Start","entrada":"Rosenborg -1.5, -2.0"},
 {"i":5,"esporte":"Futebol Feminino","tipo":"Simples","mercado":"Handicap Asiático","evento":"Lyon (F) x Chelsea [W]","entrada":"H1 (0)"},
 {"i":6,"esporte":"NBA","tipo":"Simples","mercado":"Handicap Asiático","evento":"Cleveland Cavaliers x Philadelphia 76ers","entrada":"Philadelphia 76ers (3.5)"},
 {"i":7,"esporte":"Futebol","tipo":"Simples","mercado":"Cartões","evento":"Veneza x Udinese","entrada":"Mais de 3.5"},
 {"i":8,"esporte":"Futebol","tipo":"Simples","mercado":"Chance Dupla","evento":"FC Nantes x Toulouse FC","entrada":"empate ou Toulouse FC"},
 {"i":9,"esporte":"NBA","tipo":"Simples","mercado":"Pontos + Rebotes + Assistências","evento":"Pacers x Mavericks","entrada":"Ivica Zubac +19.5 Pontos, Rebotes e Assistências"},
 {"i":10,"esporte":"NBA","tipo":"Criar aposta","mercado":"Múltiplos","evento":"Houston Rockets x Golden State ...","entrada":"Georges Niang Acima 10.5 Pontos, Acima 3.5 Rebotes, Acima 1.5 Assistências"},
 {"i":11,"esporte":"NBA","tipo":"Dupla","mercado":"Múltiplos","evento":"Dupla","entrada":"Ace Bailey Acima 17.5 Pontos, 6.5 Rebotes + Julius Randle 24.5+ Pontos"},
 {"i":12,"esporte":"Futebol","tipo":"Dupla","mercado":"Resultado Final","evento":"Dupla","entrada":"Bournemouth + Fenerbahçe"},
 {"i":13,"esporte":"Futebol","tipo":"Simples","mercado":"Resultado Final","evento":"CD Pamplona x Eibar","entrada":"Eibar 1º Tempo"},
 {"i":14,"esporte":"Futebol","tipo":"Simples","mercado":"Handicap Asiático","evento":"Leeds United x Tottenham Hotspur","entrada":"Tottenham Hotspur com PA"},
 {"i":15,"esporte":"Futebol","tipo":"Simples","mercado":"Anytimes","evento":"SK Sturm Graz x NK Celje","entrada":"Oumar Diakite"},
 {"i":16,"esporte":"NHL","tipo":"Simples","mercado":"ML","evento":"Capitals x Senators","entrada":"Capitals"},
 {"i":17,"esporte":"UFC","tipo":"Simples","mercado":"Método de vitória","evento":"Jon Jones x Tom Aspinall","entrada":"Aspinall por KO ou submissão"},
 {"i":18,"esporte":"Basquete","tipo":"Simples","mercado":"ML","evento":"Flamengo x Franca","entrada":"Franca"},
 {"i":19,"esporte":"NBA","tipo":"Criar aposta","mercado":"Múltiplos","evento":"Dupla","entrada":"Josh Hart 10+ Pontos, 8+ Rebotes, Duplo Duplo"}]
Saída:
[{"i":1,"pernas":[{"esp":"futebol","a":"Cuiabá","b":"Juventude","tipo":"1x2","lado":"b"}],"duvida":""},
 {"i":2,"pernas":[{"esp":"futebol","a":"Atalanta","b":"Lecce","tipo":"total","met":"gols","lado":"over","linha":3.75}],"duvida":""},
 {"i":3,"pernas":[{"esp":"futebol","a":"Celtic","b":"Kilmarnock","tipo":"total","met":"gols","time":"b","lado":"over","linha":0.5}],"duvida":""},
 {"i":4,"pernas":[{"esp":"futebol","a":"Rosenborg","b":"IK Start","tipo":"handicap","lado":"a","linha":-1.75}],"duvida":""},
 {"i":5,"pernas":[{"esp":"futebol","fem":true,"a":"Lyon","b":"Chelsea","tipo":"handicap","lado":"a","linha":0}],"duvida":""},
 {"i":6,"pernas":[{"esp":"nba","a":"Cleveland Cavaliers","b":"Philadelphia 76ers","tipo":"handicap","lado":"b","linha":3.5}],"duvida":""},
 {"i":7,"pernas":[{"esp":"futebol","a":"Venezia","b":"Udinese","tipo":"total","met":"cartoes","lado":"over","linha":3.5}],"duvida":""},
 {"i":8,"pernas":[{"esp":"futebol","a":"Nantes","b":"Toulouse","tipo":"dupla_chance","lado":"b_ou_empate"}],"duvida":""},
 {"i":9,"pernas":[{"esp":"nba","a":"Indiana Pacers","b":"Dallas Mavericks","tipo":"jogador","jog":"Ivica Zubac","met":"pontos+rebotes+assistencias","lado":"over","linha":19.5}],"duvida":""},
 {"i":10,"pernas":[{"esp":"nba","a":"Houston Rockets","b":"Golden State Warriors","tipo":"jogador","jog":"Georges Niang","met":"pontos","lado":"over","linha":10.5},{"esp":"nba","a":"Houston Rockets","b":"Golden State Warriors","tipo":"jogador","jog":"Georges Niang","met":"rebotes","lado":"over","linha":3.5},{"esp":"nba","a":"Houston Rockets","b":"Golden State Warriors","tipo":"jogador","jog":"Georges Niang","met":"assistencias","lado":"over","linha":1.5}],"duvida":""},
 {"i":11,"pernas":[{"esp":"nba","tipo":"jogador","jog":"Ace Bailey","met":"pontos","lado":"over","linha":17.5},{"esp":"nba","tipo":"jogador","jog":"Ace Bailey","met":"rebotes","lado":"over","linha":6.5},{"esp":"nba","tipo":"jogador","jog":"Julius Randle","met":"pontos","lado":"over","linha":24.5}],"duvida":""},
 {"i":12,"pernas":[{"esp":"futebol","a":"AFC Bournemouth","tipo":"1x2","lado":"a"},{"esp":"futebol","a":"Fenerbahce","tipo":"1x2","lado":"a"}],"duvida":""},
 {"i":13,"pernas":[{"esp":"futebol","a":"CD Pamplona","b":"Eibar","tipo":"1x2","per":"1t","lado":"b"}],"duvida":""},
 {"i":14,"pernas":[{"esp":"futebol","a":"Leeds United","b":"Tottenham Hotspur","tipo":"1x2","lado":"b","regra":"pa"}],"duvida":"mercado diz handicap, mas a entrada não tem linha; li como vitória do Tottenham com pagamento antecipado"},
 {"i":15,"pernas":[{"esp":"futebol","a":"Sturm Graz","b":"NK Celje","tipo":"jogador","jog":"Oumar Diakite","met":"gols","lado":"over","linha":0.5}],"duvida":""},
 {"i":16,"pernas":[{"esp":"nhl","a":"Washington Capitals","b":"Ottawa Senators","tipo":"vencedor","lado":"a"}],"duvida":""},
 {"i":17,"pernas":[{"esp":"mma","a":"Jon Jones","b":"Tom Aspinall","tipo":"outro"}],"duvida":""},
 {"i":18,"pernas":[{"esp":"outro"}],"duvida":""},
 {"i":19,"pernas":[{"esp":"nba","tipo":"jogador","jog":"Josh Hart","met":"pontos","lado":"over","linha":9.5},{"esp":"nba","tipo":"jogador","jog":"Josh Hart","met":"rebotes","lado":"over","linha":7.5},{"esp":"nba","tipo":"jogador","jog":"Josh Hart","met":"duplo_duplo","lado":"over","linha":0.5}],"duvida":""}]"""

SISTEMA_CASA = """Você casa apostas esportivas com jogos de uma lista. Para cada perna, diga qual jogo da lista é o jogo da aposta, ou null se ele não está na lista.
Só case com certeza de que é o MESMO jogo: mesmos times (traduções, apelidos e abreviações valem), mesma categoria. Não case time principal com sub-20, sub-23, B ou reservas, nem masculino com feminino (olhe a liga). Se a perna cita só um time, case com o jogo desse time, desde que só exista um na lista. Na dúvida, null. A maioria das pernas pode não estar na lista.

ENTRADA: {"jogos": ["id | visitante at mandante | liga | data"], "pernas": [{"k","data","evento","entrada","a","b","fem"}]}
SAÍDA: só um array JSON, um item por perna: [{"k": <k>, "id": "<id>" ou null, "a_e": "casa" ou "fora"}]. "a_e" diz se o time "a" da perna (ou o único time citado) é o mandante ("casa") ou o visitante ("fora") do jogo casado."""

def faz_fichas(cli, apostas):
    """apostas: lista de dicts com 'n' (índice). Devolve {n: ficha}."""
    lotes = [apostas[i:i + LOTE] for i in range(0, len(apostas), LOTE)]
    fichas = {}

    def um(lote):
        entrada = [{'i': a['n'], 'esporte': a['esporte'], 'tipo': a.get('tipo_aposta') or '', 'mercado': a.get('mercado') or '',
                    'evento': a.get('evento') or '', 'entrada': a.get('entrada') or ''} for a in lote]
        erro = None
        for _ in range(2):
            try:
                arr = so_json(pergunta(cli, SISTEMA_FICHA, json.dumps(entrada, ensure_ascii=False), 7000, 'ficha'))
                return {int(f['i']): f for f in arr if isinstance(f, dict) and 'i' in f}
            except Exception as e:
                erro = e
                time.sleep(2)
        log('E|ficha', repr(erro)[:300])
        return {}

    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(um, lotes):
            fichas.update(r)
    return fichas


# O que o texto da aposta diz sem margem pra dúvida e a leitura às vezes não pega (conferido nas apostas de nov e dez/2026):
# "15+ Pontos" saía ora com a linha 14,5, ora com 15 (que devolveria a aposta com 15 cravados), e duplo-duplo ficava sem apuração.
RE_DUPLO = re.compile(r"\b(tripl[oea]s?[\s-]*dupl[oa]s?|triple[\s-]*double|tripl\w*\.{2,}|dupl[oa]s?[\s-]*dupl[oa]s?|double[\s-]*double|doubl\w*\.{2,})", re.I)
RE_NOME_SOBRA = re.compile(r"(\b(acima|mais|over|marcar|fazer)\b(\s+de)?)?\s*(0[.,]5|1\+)?\s*[:(-]*\s*$", re.I)
DUPLO = {'duplo_duplo': 2, 'triplo_duplo': 3}                 # em quantas estatísticas o jogador precisa de 10 ou mais

def selecoes(txt):
    """As seleções do texto da aposta, na ordem: separadas por ' + ' ou por vírgula (a do decimal, '12,5', não separa)."""
    return [x.strip() for x in re.split(r'\s\+\s|,\s+', txt or '') if x.strip()]

def acerta_ficha(f, a):
    """Acerta na ficha o que o texto diz: 'X+' é X ou mais, e duplo-duplo é conta do jogador. Devolve a mesma ficha se não tem o que acertar."""
    pernas, txt = (f or {}).get('pernas') or [], str(a.get('entrada') or '')
    if not pernas or not txt:
        return f
    novas, mudou, segs = [], False, selecoes(txt)
    for k, p in enumerate(pernas):
        linha = num(p.get('linha')) if isinstance(p, dict) else None
        if linha and linha == int(linha) and p.get('tipo') in ('jogador', 'total') and p.get('lado') == 'over':
            n = str(int(linha))
            if re.search(rf'(?<![\d.,]){n}\+(?!\s*\d)', txt) and not re.search(rf'\b(acima|over|mais)\s+(de\s+)?{n}(?![\d.,+])', txt, re.I):
                p, mudou = dict(p, linha=linha - 0.5), True
        elif isinstance(p, dict) and p.get('esp') == 'nba' and p.get('tipo') in ('outro', None) and len(segs) == len(pernas):
            m = RE_DUPLO.search(segs[k])
            if m and not re.search(r'\bn[ãa]o\b', segs[k], re.I):
                jog = RE_NOME_SOBRA.sub('', segs[k][:m.start()]).strip()
                jog = jog or next((q['jog'] for q in reversed(novas) if isinstance(q, dict) and q.get('jog')), None)
                if jog:
                    p, mudou = dict(p, tipo='jogador', jog=jog, met='triplo_duplo' if m.group(1).lower().startswith('tripl') else 'duplo_duplo',
                                    lado='over', linha=0.5), True
        novas.append(p)
    duvida = duvida_que_fica(f.get('duvida'), novas)
    if not mudou and duvida == (f.get('duvida') or ''):
        return f
    return dict(f, pernas=novas, duvida=duvida)

def acerta_linhas(apostas, linhas):
    """Põe a ficha certa em cada linha já gravada. A aposta em aberto que o robô tinha largado por causa de um duplo-duplo volta pra fila."""
    for a in apostas:
        l = linhas.get(a['id'])
        if not l or not l.get('ficha'):
            continue
        f = acerta_ficha(l['ficha'], a)
        if f is not l['ficha']:
            l['ficha'] = f
            if l.get('final') and l.get('classe') == 'mercado' and a.get('status') == 'PENDING' and not l.get('status_proposto'):
                l.update(final=False, proxima_em=None)

def duvida_que_fica(txt, pernas):
    """Tira da dúvida da leitura o que as regras de 'X+' e de duplo-duplo já respondem; o resto fica como veio."""
    fica = []
    tem_duplo = any(isinstance(p, dict) and p.get('met') in DUPLO for p in pernas) and not any(isinstance(p, dict) and p.get('tipo') in ('outro', None) for p in pernas)
    for x in re.split(r'\s*;\s*', txt or ''):
        problema = re.search(r"cortad|\.\.\.|n[ãa]o parece|nenhum dos|incomplet|assumid|\bsoma\b|dois times|evento|jogos?\b|n[ãa]o aparece|mas pode ser outra", x, re.I)
        do_mais = re.search(r"\b\d+\+|\b[XN]\+|linhas? inteiras?|valor exato|\.5\b", x)
        da_casa = re.search(r"^(e |idem|se a (casa|apura)|se o (sistema|programa)|a (casa|apura)|confirm|n[ãa]o sei se a casa|n[ãa]o [ée] claro se a casa|o usual|em estat|a diferen|vale tamb|equivalen|converti|supondo)", x, re.I)
        if x and (problema or not (do_mais or da_casa or (tem_duplo and (RE_DUPLO.search(x) or re.search(r'dupl[oa]|double|tripl', x, re.I))))):
            fica.append(x)
    return '; '.join(fica)

def duvida_do_evento(duvida, lista, pernas):
    """A dúvida é só do nome do time que veio cortado ("evento cortado ('New Yor...'); li como New York Knicks") e quem responde é o jogo:
    todas as pernas são de jogador e cada um estava no jogo achado. Aí não pede conferência."""
    partes = [x for x in re.split(r'\s*;\s*', duvida or '') if x]
    return (bool(partes) and all(re.match(r"evento (veio )?cortad|(li|assumi) (como |o (primeiro|segundo) time como |[A-ZÀ-Ý])", x) for x in partes)
            and re.match(r'evento', partes[0]) is not None and all(isinstance(p, dict) and p.get('tipo') == 'jogador' for p in lista)
            and len(pernas) == len(lista) and all(s in ('WON', 'LOST') for _, s, _, _ in pernas))


# ------------------------------------------------------------------ fonte de placar
SES = requests.Session()
SES.headers['User-Agent'] = 'rm-apurador-piloto/0.1 (python-requests)'

# Quando a fonte recusa ou cai, "não achei o jogo" não quer dizer nada: o robô para de perguntar por um tempo
# (5 min, dobrando até 30) e, enquanto isso, não mexe nas apostas nem esquece os jogos que já tinha achado.
# Em 02/12/2026 a ESPN passou a recusar o robô às 14h42 e ele, sem saber, apagava os jogos achados e calava os avisos.
PAUSA_MIN, PAUSA_MAX = 300, 1800
FONTE = {'fora_desde': None, 'ate': 0.0, 'espera': 0, 'motivo': '', 'falhas': 0, 'log': 0.0}
_FONTE_TRAVA = threading.Lock()

def fonte_fora():
    """Desde quando a fonte de placar está recusando ou fora do ar (datetime); None quando está respondendo."""
    return FONTE['fora_desde']

def em_pausa():
    return bool(FONTE['fora_desde']) and time.time() < FONTE['ate']

def fonte_falhou(motivo):
    """A fonte não respondeu (recusou, deu erro ou caiu): conta a falha, avisa no log e pausa as perguntas."""
    with _FONTE_TRAVA:
        agora = time.time()
        FONTE['falhas'] += 1
        FONTE['motivo'] = motivo
        if not FONTE['fora_desde']:
            FONTE.update(fora_desde=agora_utc(), espera=PAUSA_MIN, log=agora)
            log(f'PLACAR FORA: a ESPN não respondeu ({motivo}); a apuração e os avisos dos jogos esperam '
                f'e o robô pergunta de novo em {PAUSA_MIN // 60} min')
        else:
            FONTE['espera'] = min(PAUSA_MAX, max(PAUSA_MIN, FONTE['espera'] * 2))
            if agora - FONTE['log'] >= 1800:
                FONTE['log'] = agora
                log(f"placar ainda fora desde {FONTE['fora_desde'].astimezone(BRT).strftime('%d/%m %H:%M')} ({motivo}); "
                    f"pergunto de novo em {FONTE['espera'] // 60} min")
        FONTE['ate'] = agora + FONTE['espera']

def fonte_voltou():
    with _FONTE_TRAVA:
        if FONTE['fora_desde']:
            log(f"PLACAR VOLTOU: a ESPN respondeu de novo (estava fora desde "
                f"{FONTE['fora_desde'].astimezone(BRT).strftime('%d/%m %H:%M')}, {FONTE['motivo']})")
        FONTE.update(fora_desde=None, ate=0.0, espera=0, motivo='')

def espn(url):
    if em_pausa():
        with _FONTE_TRAVA:
            FONTE['falhas'] += 1                     # em pausa: nem pergunta
        return None
    motivo = ''
    for tent in range(3):
        try:
            r = SES.get(url, timeout=30)
            N_REQ[0] += 1
            if r.status_code == 200:
                dados = r.json()
                fonte_voltou()
                return dados
            if r.status_code in (400, 404):
                fonte_voltou()                       # a fonte respondeu: só não tem esse dado
                return None
            motivo = f'HTTP {r.status_code}'
            if r.status_code in (401, 403, 429):
                break                                # recusou: insistir na hora só prolonga a recusa
        except Exception as e:
            motivo = type(e).__name__
        time.sleep(1.5 * (tent + 1))
    fonte_falhou(motivo or 'sem resposta')
    return None

def inteiro(v):
    try:
        return int(float(v))
    except Exception:
        return None

def normaliza(esp, e, d_espn):
    out = []
    comps = e.get('competitions') or []
    if esp != 'mma':
        comps = comps[:1]
    for c in comps:
        try:
            cs = c.get('competitors') or []
            if len(cs) != 2:
                continue
            times = []
            for x in cs:
                t = x.get('team') or x.get('athlete') or {}
                nomes = [t.get(k) for k in ('displayName', 'shortDisplayName', 'name', 'fullName') if t.get(k)]      # sem 'location': cidade sozinha confunde (Los Angeles, Manchester)
                linhas = []
                for l in (x.get('linescores') or []):
                    v = l.get('value') if isinstance(l, dict) else None
                    if v is None and isinstance(l, dict):
                        v = l.get('displayValue')
                    linhas.append(inteiro(v))
                sc = x.get('score')
                times.append({'id': str(x.get('id') or t.get('id') or ''), 'nomes': nomes,
                              'vn': sorted({norm(n) for n in nomes} - {''}),
                              'abrev': (t.get('abbreviation') or '').lower(),
                              'casa': x.get('homeAway') == 'home',
                              'placar': inteiro(sc.get('value') if isinstance(sc, dict) else sc),
                              'linhas': linhas, 'venceu': x.get('winner')})
            tipo = ((c.get('status') or e.get('status') or {}).get('type') or {})
            m = re.match(r'(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)', c.get('date') or e.get('date') or '')
            if not m:
                continue
            utc = datetime(*[int(g) for g in m.groups()], tzinfo=timezone.utc)
            out.append({'esp': esp, 'id': str(c.get('id') or e.get('id')), 'ev_id': str(e.get('id')),
                        'liga': ' '.join(x for x in ((e.get('season') or {}).get('slug'), c.get('altGameNote')) if x), 'utc': utc,
                        'dia_brt': utc.astimezone(BRT).date(), 'dia_espn': d_espn,
                        'status': tipo.get('name') or '', 'completo': bool(tipo.get('completed')),
                        'estado': tipo.get('state') or '', 'detalhe': tipo.get('shortDetail') or tipo.get('detail') or '',
                        'times': times, 'detalhes': c.get('details') or []})
        except Exception:
            log('E|normaliza', traceback.format_exc()[-300:].replace('\n', ' / '))
    return out

HL = highlightly.Highlightly(os.environ['HIGHLIGHTLY_KEY'].strip(), norm, log, agora=lambda: agora_utc(), dorme=lambda s: time.sleep(s)) \
    if os.environ.get('HIGHLIGHTLY_KEY', '').strip() and HL_MODO in ('ensaio', 'ligado') else None

def hl_ativa():
    """A segunda fonte vale agora? No ensaio, só dentro dele: o resto do robô segue como se ela não existisse."""
    return HL is not None and (HL_MODO == 'ligado' or ENSAIANDO[0])

def hl_pode(esp, d, vizinho=False):
    """A Highlightly pode ler este dia sem estourar a cota: a rodada da NBA é um pedido só; a lista do futebol são vários,
    e só vale a de hoje e, pra aposta que ficou aberta, a de ontem. Dia já lido não custa nada."""
    if not hl_ativa() or esp not in highlightly.HOST:
        return False
    if HL.tem(esp, d):
        return True
    dias = (d - agora_utc().astimezone(BRT).date()).days
    return -2 <= dias <= 1 if esp == 'nba' else (not vizinho and dias in (0, -1))

def tem_fonte(esp, d, vizinho=False):
    """Alguma fonte responde por este esporte neste dia? Com a ESPN no ar, sempre; com ela fora, o que a Highlightly cobre."""
    return not (hl_ativa() and fonte_fora()) or hl_pode(esp, d, vizinho)

PLACARES, RESUMOS = {}, {}      # PLACARES é limpo a cada ciclo; RESUMOS guarda (quando, dados)

def jogos_do_dia(esp, d):
    k = (esp, d.strftime('%Y%m%d'))
    if k not in PLACARES:
        if hl_ativa() and HL.tem(esp, d):              # dia que já está com a Highlightly fica com ela: os jogos têm o número dela
            PLACARES[k] = HL.lista(esp, d) or []
            return PLACARES[k]
        j = espn(f'{ESPN}/{CAM[esp]}/scoreboard?dates={k[1]}&limit=900')
        time.sleep(0.12)
        if j is None and fonte_fora():
            lista = HL.lista(esp, d) if hl_pode(esp, d) else None
            if lista is None:
                MUDO[0] += 1
            PLACARES[k] = lista or []
        else:
            PLACARES[k] = [x for e in ((j or {}).get('events') or []) for x in normaliza(esp, e, d)]
    return PLACARES[k]

def candidatos(esp, D):
    vistos = {}
    for dd in (0, -1, 1):
        if dd and not tem_fonte(esp, D + timedelta(days=dd), vizinho=True):
            continue
        for j in jogos_do_dia(esp, D + timedelta(days=dd)):
            vistos.setdefault(j['id'], j)
    return [j for j in vistos.values() if abs((j['dia_brt'] - D).days) <= 1]

def enxuga(esp, r):
    """Guarda do resumo do jogo só o que a apuração usa."""
    out = {'times': {}, 'jogadores': [], 'linhas': {}, 'fonte_box': None, 'parciais': []}
    for k in (r.get('keyEvents') or []):                     # placar corrido, do texto de cada gol
        if isinstance(k, dict) and k.get('scoringPlay') and not k.get('shootout'):
            m = re.search(r'(\d+), [^.]*? (\d+)\.', k.get('text') or '')
            out['parciais'].append((int(m.group(1)), int(m.group(2))) if m else None)
    box = r.get('boxscore') or {}
    for t in (box.get('teams') or []):
        tid = str((t.get('team') or {}).get('id'))
        out['times'][tid] = {s.get('name'): s.get('displayValue') for s in (t.get('statistics') or []) if isinstance(s, dict)}
    for t in (box.get('players') or []):                      # NBA, NHL, NFL
        tid = str((t.get('team') or {}).get('id'))
        for g in (t.get('statistics') or []):
            chaves = g.get('keys') or []
            for a in (g.get('athletes') or []):
                at = a.get('athlete') or {}
                out['jogadores'].append({'time': tid, 'grupo': g.get('name') or '',
                                         'nomes': [n for n in (at.get('displayName'), at.get('fullName')) if n],
                                         'fora': bool(a.get('didNotPlay')) or not (a.get('stats') or []),
                                         'stats': dict(zip(chaves, a.get('stats') or []))})
    for t in (r.get('rosters') or []):                        # futebol
        tid = str((t.get('team') or {}).get('id'))
        for a in (t.get('roster') or []):
            at = a.get('athlete') or {}
            st = {s.get('name'): s.get('value') for s in (a.get('stats') or []) if isinstance(s, dict)}
            jogou = bool(a.get('starter')) or bool(a.get('subbedIn')) or (st.get('appearances') or 0) >= 1
            out['jogadores'].append({'time': tid, 'grupo': 'futebol',
                                     'nomes': [n for n in (at.get('displayName'), at.get('fullName')) if n],
                                     'fora': not jogou, 'stats': st, 'tem_stats': bool(st)})
    hc = ((r.get('header') or {}).get('competitions') or [{}])[0]
    out['fonte_box'] = hc.get('boxscoreSource')
    for c in (hc.get('competitors') or []):
        out['linhas'][str(c.get('id'))] = [inteiro(l.get('displayValue')) for l in (c.get('linescores') or []) if isinstance(l, dict)]
    return out

def resumo(jogo, jogadores=False):
    """Resumo do jogo (estatísticas e jogadores). Jogo recente é relido a cada 10 min: os números ainda mudam.
    jogadores: quem chama precisa dos jogadores (na Highlightly, é outro pedido)."""
    if jogo.get('fonte') == 'hl':
        r = HL.resumo(jogo, jogadores) if HL else None
        if r is None and (HL is None or HL.em_pausa(jogo['esp'])):
            MUDO[0] += 1
        return r
    k = (jogo['esp'], jogo['ev_id'])
    v = RESUMOS.get(k)
    validade = 600 if agora_utc() - jogo['utc'] < timedelta(hours=8) else 172800
    if v and time.time() - v[0] < validade:
        return v[1]
    r = espn(f"{ESPN}/{CAM[jogo['esp']]}/summary?event={jogo['ev_id']}")
    if r is None and fonte_fora():                  # a fonte não respondeu: não vale guardar "sem dado"
        MUDO[0] += 1
        return None
    d = enxuga(jogo['esp'], r) if isinstance(r, dict) else None
    if len(RESUMOS) > 500:
        for kk in sorted(RESUMOS, key=lambda x: RESUMOS[x][0])[:200]:
            RESUMOS.pop(kk, None)
    RESUMOS[k] = (time.time(), d)
    time.sleep(0.12)
    return d

RE_FEM = re.compile(r'women|nwsl|femen|femin|frauen|damen|dames|vrouwen|kvinn|ladies|damall|liga-f|wsl|she-?believes', re.I)

def eh_fem(j):
    return bool(RE_FEM.search(j.get('liga') or ''))

def sim_time(n, t):
    if not n:
        return 0.0
    s = max([sim(n, v) for v in t['vn']] or [0.0])
    if t['abrev'] and n.replace(' ', '') == t['abrev']:
        s = max(s, 0.95)
    return s

NOTURNO = ('nba', 'nhl', 'nfl')     # esporte americano: a aposta é planilhada na noite do jogo, também quando ele começa depois da meia-noite daqui

def noite_de(j):
    """O dia em que a aposta deste jogo é planilhada: o da noite nos esportes americanos (o jogo da 0h30 é da noite anterior), o de Brasília nos outros."""
    return j['dia_espn'] if j['esp'] in NOTURNO else j['dia_brt']

def prioridade(j, D, criada=None):
    """Quanto o jogo bate com o dia da aposta: 0 ou 1 é o dia dela; 2, o vizinho; 3, quase certo que não é o jogo dela.
    3 = nos esportes americanos, o jogo de outra noite que já tinha acabado quando a aposta foi feita: em 18 e 21/11/2026, cinco duplas de
    jogador, feitas de manhã e de tarde, saíram com os números do jogo da madrugada. Só vale com os dois times no texto (aposta planilhada
    depois do jogo), e se não houver outro jogo deles."""
    if noite_de(j) == D:
        return 0
    if j['esp'] in NOTURNO and criada and criada >= j['utc'] + timedelta(minutes=DUR[j['esp']], hours=3):
        return 3
    return 1 if D in (j['dia_brt'], j['dia_espn']) else 2

def rotulo_jogo(j):
    t0, t1 = j['times']
    casa, fora = (t0, t1) if t0['casa'] else (t1, t0)
    return f"{(casa['nomes'] or ['?'])[0]} {casa['placar']}x{fora['placar']} {(fora['nomes'] or ['?'])[0]} [{j['status'].replace('STATUS_', '')} {j['dia_brt']}]"

def acha_jogo(p, D, fem, criada=None):
    """Casa a perna com um jogo pelo nome dos times. Devolve (jogo, ia, motivo)."""
    esp = p['esp']
    a, b = norm(p.get('a')), norm(p.get('b'))
    cands = candidatos(esp, D)
    if esp == 'futebol':
        cands = [j for j in cands if eh_fem(j) == bool(fem)]
        if not (highlightly.eh_base(p.get('a')) or highlightly.eh_base(p.get('b'))):
            cands = [j for j in cands if not j.get('base')]            # sub-20, time B e reservas: só se a aposta diz
    achados = []
    for j in cands:
        t0, t1 = j['times']
        if a and b:
            d = min(sim_time(a, t0), sim_time(b, t1))
            i = min(sim_time(a, t1), sim_time(b, t0))
            s, ia = (d, 0) if d >= i else (i, 1)
            if s >= 0.86:          # igual, contido ou quase igual; parecido de longe (Clippers x Lakers) não vale
                achados.append((prioridade(j, D, criada), -s, j, ia))
        elif a or b:
            n = a or b
            s0, s1 = sim_time(n, t0), sim_time(n, t1)
            s, ix = (s0, 0) if s0 >= s1 else (s1, 1)
            if s >= 0.9 and prioridade(j, D, criada) <= 1:      # um time só é prova fraca: só vale jogo do próprio dia
                achados.append((prioridade(j, D, criada), -s, j, ix if a else 1 - ix))
    if not achados:
        return None, None, 'sem_jogo'
    achados.sort(key=lambda x: (x[0], x[1]))
    top = achados[0]
    rivais = [x for x in achados[1:] if x[0] == top[0] and x[2]['id'] != top[2]['id'] and -x[1] >= -top[1] - 0.06]
    if rivais:
        return None, None, 'ambiguo'
    return top[2], top[3], None

def acha_jogador(nome, lista, com_nota=False):
    alvo = norm_p(nome)
    notas = {}
    for j in lista:
        s = max([sim_p(alvo, norm_p(n)) for n in j['nomes']] or [0.0])
        chave = norm_p((j['nomes'] or [''])[0])
        if s > notas.get(chave, 0):
            notas[chave] = s
    ordem = sorted(notas.items(), key=lambda x: -x[1])
    achou = None
    if ordem and ordem[0][1] >= 0.86 and not (len(ordem) > 1 and ordem[1][1] > ordem[0][1] - 0.04):
        achou = ordem[0]
    if com_nota:
        return achou or (None, 0.0)
    return achou[0] if achou else None

def onde_jogam(linhas, casados):
    """Em que jogo está cada jogador, pelas apostas que dizem o jogo: {(esporte, nome): {id do jogo}}."""
    onde = {}
    def anota(p, jid):
        if isinstance(p, dict) and p.get('tipo') == 'jogador' and p.get('jog'):
            onde.setdefault((p.get('esp'), norm_p(p['jog'])), set()).add(str(jid))
    for i, l in linhas.items():
        pernas = (l.get('ficha') or {}).get('pernas') or []
        for g in (l.get('jogos') or []):
            if isinstance(g, dict) and g.get('como') in ('nome', 'modelo') and isinstance(g.get('k'), int) and g['k'] < len(pernas):
                anota(pernas[g['k']], g.get('id'))
        for k, p in enumerate(pernas):                          # e as que acabaram de achar o jogo, neste mesmo ciclo
            j, _, como = casados.get((i, k)) or (None, None, None)
            if j and como in ('nome', 'modelo'):
                anota(p, j['id'])
    return onde

def jogo_da_noite(p, D, criada, onde):
    """A aposta que só traz o nome do jogador ("Luke Kornet ... + Adem Bona ..."): o jogo dele na noite dela, pelas outras apostas que dizem
    o jogo. None se nenhuma diz ou se elas não concordam. Nas 389 pernas assim de nov e dez/2026, achou 360 e não errou nenhuma."""
    alvo = norm_p(p.get('jog'))
    nomes = [alvo] if (p['esp'], alvo) in onde else [n for e, n in onde if e == p['esp'] and sim_p(alvo, n) >= 0.88]
    ids = {i for n in nomes for i in onde[(p['esp'], n)]}
    if not ids:
        return None
    dele = [(prioridade(j, D, criada), j) for j in candidatos(p['esp'], D) if j['id'] in ids]
    for pr in (0, 1):
        grupo = [j for x, j in dele if x == pr]
        if grupo:
            return grupo[0] if len(grupo) == 1 else None
    return None

def acha_jogo_do_jogador(p, D, criada=None):
    """Perna de jogador sem jogo no texto: procura o jogador nos jogos do dia que já terminaram."""
    esp = p['esp']
    if esp not in ('nba', 'nhl', 'nfl'):
        return None, None, 'sem_jogo'
    cands = candidatos(esp, D)
    for pr in (0, 1, 2):
        grupo = [c for c in cands if prioridade(c, D, criada) == pr]
        achou, falta = [], False
        for j in grupo:
            if not j['completo']:
                continue
            r = resumo(j, True)
            falta = falta or (j.get('fonte') == 'hl' and not (r and r['jogadores']))
            if r:
                chave, nota = acha_jogador(p.get('jog'), r['jogadores'], True)
                if chave:
                    achou.append((nota, j))
        if achou:
            melhor = max(n for n, _ in achou)
            tops = [j for n, j in achou if n >= melhor - 0.001]
            if len(tops) == 1:
                return tops[0], 0, None
            return None, None, 'ambiguo'
        if pr <= 1 and (falta or any(not j['completo'] for j in grupo)):
            return None, None, 'aguarda'          # o jogo dele pode ser um dos que ainda não acabaram, ou que a fonte ainda não fechou
    return None, None, 'sem_jogo'

def mais_parecidos(cands, itens, teto=160):
    """A Highlightly tem centenas de jogos por dia: pro modelo vão só os mais parecidos com o que se procura."""
    if len(cands) <= teto:
        return cands
    nomes = {norm(p.get(k)) for _, p, _ in itens for k in ('a', 'b')} - {''}
    nota = lambda j: max([sim_time(n, t) for n in nomes for t in j['times']] or [0.0])
    return sorted(cands, key=nota, reverse=True)[:teto]

def casa_pelo_modelo(cli, pendentes):
    """pendentes: [(chave, perna, aposta, D)]. Devolve {chave: (jogo, ia)} só para o que o modelo casou."""
    grupos = {}
    for chave, p, ap, D in pendentes:
        grupos.setdefault((p['esp'], D), []).append((chave, p, ap))
    achados = {}

    def um(item):
        (esp, D), itens = item
        cands = mais_parecidos([j for j in candidatos(esp, D) if prioridade(j, D) <= 1], itens)
        if not cands:
            return {}
        porid = {j['id']: j for j in cands}
        linhas = []
        for j in cands:
            t0, t1 = j['times']
            casa, fora = (t0, t1) if t0['casa'] else (t1, t0)
            linhas.append(f"{j['id']} | {(fora['nomes'] or ['?'])[0]} at {(casa['nomes'] or ['?'])[0]} | {j['liga']} | {j['dia_brt']}")
        pernas = [{'k': n, 'data': str(D), 'evento': ap.get('evento') or '', 'entrada': ap.get('entrada') or '',
                   'a': p.get('a'), 'b': p.get('b'), 'fem': bool(p.get('fem'))} for n, (_, p, ap) in enumerate(itens)]
        try:
            arr = so_json(pergunta(cli, SISTEMA_CASA, json.dumps({'jogos': linhas, 'pernas': pernas}, ensure_ascii=False), 3000, 'casa'))
        except Exception as e:
            log('E|casa', repr(e)[:300])
            return {}
        out = {}
        for r in arr:
            try:
                j = porid.get(str(r.get('id')))
                if not j:
                    continue
                chave = itens[int(r['k'])][0]
                casa_e = (r.get('a_e') or 'casa') == 'casa'
                ia = 0 if j['times'][0]['casa'] == casa_e else 1
                out[chave] = (j, ia)
            except Exception:
                pass
        return out

    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        for r in ex.map(um, list(grupos.items())):
            achados.update(r)
    return achados


# ------------------------------------------------------------------ regras de apuração
class NaoSei(Exception):
    def __init__(self, classe, motivo):
        super().__init__(motivo)
        self.classe, self.motivo = classe, motivo

def meias(linha):
    return [linha] if round(linha * 4) % 2 == 0 else [linha - 0.25, linha + 0.25]

def junta(rs):
    if len(rs) == 1:
        return {'W': 'WON', 'L': 'LOST', 'P': 'VOID'}[rs[0]]
    return {'WW': 'WON', 'LL': 'LOST', 'PW': 'HALF WON', 'LP': 'HALF LOST', 'PP': 'VOID'}.get(''.join(sorted(rs)))

def cmp_total(valor, linha, lado):
    rs = []
    for l in meias(linha):
        d = valor - l
        rs.append('P' if abs(d) < 1e-9 else ('W' if (d > 0) == (lado == 'over') else 'L'))
    return junta(rs)

def cmp_handicap(meu, outro, linha):
    rs = []
    for l in meias(linha):
        d = meu + l - outro
        rs.append('P' if abs(d) < 1e-9 else ('W' if d > 0 else 'L'))
    return junta(rs)

REGULAR = {'nba': 4, 'nfl': 4, 'nhl': 3}

def placar(jogo, per, regulamentar):
    """(a0, a1) na ordem de jogo['times']."""
    esp, ts = jogo['esp'], jogo['times']
    fim = (ts[0]['placar'], ts[1]['placar'])
    if esp == 'futebol':
        normal = jogo['status'] == 'STATUS_FULL_TIME'
        if per == 'jogo' and normal:
            pass
        else:
            r = resumo(jogo) or {}
            ls = [r.get('linhas', {}).get(t['id']) or [] for t in ts]
            if any(len(l) < 2 or None in l[:2] for l in ls):
                raise NaoSei('sem_dado', 'sem placar por tempo')
            if per == 'jogo':
                fim = (ls[0][0] + ls[0][1], ls[1][0] + ls[1][1])      # 90 minutos de jogo com prorrogação
            elif per in ('1t', '2t'):
                k = 0 if per == '1t' else 1
                fim = (ls[0][k], ls[1][k])
            else:
                raise NaoSei('mercado', 'período ' + per)
    else:
        ls = [t['linhas'] for t in ts]
        n = REGULAR.get(esp)
        if per == 'jogo':
            if regulamentar:
                if not n or any(len(l) < n or None in l[:n] for l in ls):
                    raise NaoSei('sem_dado', 'sem placar por período')
                fim = (sum(ls[0][:n]), sum(ls[1][:n]))
        else:
            idx = {'q1': [0], 'q2': [1], 'q3': [2], 'q4': [3], '1p': [0], '2p': [1], '3p': [2],
                   '1t': [0, 1], '2t': [2, 3]}.get(per)
            if idx is None or (per in ('1t', '2t') and esp == 'nhl'):
                raise NaoSei('mercado', 'período ' + per)
            if any(len(l) <= max(idx) or None in [l[i] for i in idx] for l in ls):
                raise NaoSei('sem_dado', 'sem placar por período')
            if per == '2t' and n and any(len(l) > n for l in ls):
                raise NaoSei('regra_casa', '2ª metade com prorrogação')
            fim = (sum(ls[0][i] for i in idx), sum(ls[1][i] for i in idx))
    if fim[0] is None or fim[1] is None:
        raise NaoSei('sem_dado', 'sem placar')
    return fim

STAT_FUT = {'escanteios': 'wonCorners', 'chutes': 'totalShots', 'chutes_no_gol': 'shotsOnTarget', 'faltas': 'foulsCommitted',
            'impedimentos': 'offsides', 'defesas': 'saves'}

def stat_time(jogo, met):
    """Faixa (mínimo, máximo) da estatística de cada time, na ordem de jogo['times'].
    Cartão com vermelho vira faixa: cada casa conta o vermelho e o segundo amarelo de um jeito."""
    if jogo['esp'] != 'futebol':
        raise NaoSei('mercado', 'estatística de time: ' + str(met))
    r = resumo(jogo)
    if not r:
        raise NaoSei('sem_dado', 'sem resumo do jogo')
    out = []
    for t in jogo['times']:
        st = r['times'].get(t['id']) or {}
        if met == 'cartoes':
            y, v = num(st.get('yellowCards')), num(st.get('redCards'))
            if y is None or v is None:
                raise NaoSei('sem_dado', 'fonte sem cartões deste jogo')
            out.append((max(y - v, 0), y + 2 * v))
        elif met in STAT_FUT:
            x = num(st.get(STAT_FUT[met]))
            if x is None:
                raise NaoSei('sem_dado', 'fonte sem ' + met + ' deste jogo')
            out.append((x, x))
        else:
            raise NaoSei('mercado', 'métrica ' + str(met))
    return out

# contagem que varia de uma casa pra outra: perto da linha o robô propõe, mas não fecha sozinho
FOLGA = {'cartoes': 1.0, 'escanteios': 1.0, 'chutes_no_gol': 1.0, 'impedimentos': 1.0, 'defesas': 1.0, 'chutes': 2.0, 'faltas': 2.0}

MET_NBA = {'pontos': 'points', 'rebotes': 'rebounds', 'assistencias': 'assists', 'roubos': 'steals', 'tocos': 'blocks',
           'turnovers': 'turnovers', 'triplos': 'threePointFieldGoalsMade-threePointFieldGoalsAttempted'}
MET_FUT = {'gols': 'totalGoals', 'assistencias': 'goalAssists', 'chutes': 'totalShots', 'chutes_no_gol': 'shotsOnTarget',
           'faltas': 'foulsCommitted', 'faltas_cometidas': 'foulsCommitted', 'faltas_sofridas': 'foulsSuffered', 'defesas': 'saves'}
MET_NFL = {'recepcoes': ('receiving', 'receptions'), 'jardas_recebidas': ('receiving', 'receivingYards'),
           'jardas_corridas': ('rushing', 'rushingYards'), 'jardas_passe': ('passing', 'passingYards')}
MET_NHL = {'gols': 'goals', 'assistencias': 'assists', 'chutes': 'shotsTotal', 'chutes_no_gol': 'shotsTotal', 'defesas': 'saves'}

CINCO = (('points', 'pts'), ('rebounds', 'reb'), ('assists', 'ast'), ('steals', 'roubos'), ('blocks', 'tocos'))   # as que contam pro duplo-duplo

def quantos_de_dez(stats):
    """Em quantas estatísticas o jogador tem 10 ou mais; None se a fonte não trouxe as três principais."""
    if any(num(stats.get(k)) is None for k, _ in CINCO[:3]):
        return None
    return sum(1 for k, _ in CINCO if (num(stats.get(k)) or 0) >= 10)

def numeros_do_duplo(esp, jogadores, nome):
    """'11 pts, 7 reb, 3 ast' do jogador, com roubos e tocos só quando pesam na conta. Vazio se não deu pra ver."""
    chave = acha_jogador(nome, jogadores) if esp == 'nba' else None
    j = next((j for j in jogadores if chave and norm_p((j['nomes'] or [''])[0]) == chave), None)
    if not j or j['fora']:
        return ''
    v = [(num(j['stats'].get(k)), n) for k, n in CINCO]
    return ', '.join(f'{x:g} {n}' for i, (x, n) in enumerate(v) if x is not None and (i < 3 or x >= 5))

def stat_jogador(jogo, nome, met):
    """Valor da estatística do jogador no jogo, ou 'VOID' se ele não jogou."""
    r = resumo(jogo, True)
    if not r or not r['jogadores']:
        raise NaoSei('sem_dado', 'fonte sem jogadores deste jogo')
    return stat_na_lista(jogo['esp'], r['jogadores'], nome, met)

def stat_na_lista(esp, jogadores, nome, met):
    """Valor da estatística do jogador nesta lista (a do jogo acabado ou a de agora), ou 'VOID' se ele não jogou."""
    chave = acha_jogador(nome, jogadores)
    if not chave:
        raise NaoSei('sem_dado', 'jogador não achado: ' + str(nome))
    linhas = [j for j in jogadores if norm_p((j['nomes'] or [''])[0]) == chave]
    if all(j['fora'] for j in linhas):
        return 'VOID'
    total = 0.0
    for parte in str(met or '').split('+'):
        parte = parte.strip()
        if esp == 'nba' and parte in DUPLO:
            v = quantos_de_dez(linhas[0]['stats'])
            if v is None:
                raise NaoSei('sem_dado', 'fonte sem os números do jogador')
            v = float(v >= DUPLO[parte])
        elif esp == 'nba':
            k = MET_NBA.get(parte)
            v = linhas[0]['stats'].get(k) if k else None
            if isinstance(v, str) and '-' in v and parte == 'triplos':
                v = v.split('-')[0]
        elif esp == 'futebol':
            if not linhas[0].get('tem_stats'):
                raise NaoSei('sem_dado', 'fonte sem números do jogador')
            k = MET_FUT.get(parte)
            v = linhas[0]['stats'].get(k) if k else None
        elif esp == 'nfl':
            g, k = MET_NFL.get(parte, (None, None))
            achou = [j for j in linhas if j['grupo'] == g]
            v = (achou[0]['stats'].get(k) if achou else 0) if g else None
        elif esp == 'nhl':
            if parte == 'pontos':
                v = (num(linhas[0]['stats'].get('goals')) or 0) + (num(linhas[0]['stats'].get('assists')) or 0) \
                    if 'goals' in linhas[0]['stats'] else None
            else:
                k = MET_NHL.get(parte)
                v = next((j['stats'].get(k) for j in linhas if k in j['stats']), None) if k else None
        else:
            v = None
        v = num(v)
        if v is None:
            raise NaoSei('mercado', 'métrica de jogador: ' + parte)
        total += v
    return total


def liderou_por_2(jogo, idx):
    """True/False se o time chegou a abrir 2 gols de vantagem; None se a fonte não deixa saber."""
    if jogo['status'] != 'STATUS_FULL_TIME':
        return None
    ts = jogo['times']
    fim = (ts[0]['placar'] or 0, ts[1]['placar'] or 0)
    # 1) pela lista de gols do placar (quando não tem gol contra)
    gols = [d for d in jogo['detalhes'] if isinstance(d, dict) and d.get('scoringPlay') and not d.get('shootout')]
    if len(gols) == sum(fim) and not any(g.get('ownGoal') for g in gols):
        s, ids, ok = [0, 0], [t['id'] for t in ts], True
        for g in gols:
            tid = str((g.get('team') or {}).get('id'))
            if tid not in ids:
                ok = False
                break
            s[ids.index(tid)] += 1
            if s[idx] - s[1 - idx] >= 2:
                return True
        if ok and tuple(s) == fim:
            return False
    # 2) pelo placar corrido no texto de cada gol ("Goal! Casa 1, Fora 0."), conferindo se fecha com o final
    par = (resumo(jogo) or {}).get('parciais') or []
    if not par or None in par or len(par) != sum(fim):
        return None
    casa = 0 if ts[0]['casa'] else 1
    ant = (0, 0)
    for p in par:
        if sum(p) != sum(ant) + 1 or p[0] < ant[0] or p[1] < ant[1]:
            return None
        ant = p
    if tuple(ant) != (ts[casa]['placar'], ts[1 - casa]['placar']):
        return None
    meu = 0 if idx == casa else 1
    return any(p[meu] - p[1 - meu] >= 2 for p in par)

def apura_perna(p, jogo, ia, ap, so_regulamentar=False):
    """Devolve (status, prova, ressalva). Levanta NaoSei quando não dá pra apurar com segurança.
    so_regulamentar: conta só o tempo regulamentar (hóquei sem a prorrogação e os pênaltis)."""
    esp, tipo = p['esp'], p.get('tipo')
    per, lado, met = p.get('per') or 'jogo', p.get('lado'), p.get('met')
    linha = num(p.get('linha')) if p.get('linha') is not None else None
    if not jogo['completo']:
        raise NaoSei('nao_terminou', jogo['status'])
    if esp == 'futebol' and jogo['status'] not in ('STATUS_FULL_TIME', 'STATUS_FINAL_AET', 'STATUS_FINAL_PEN'):
        raise NaoSei('nao_terminou', jogo['status'])
    ib = 1 - ia
    ev = rotulo_jogo(jogo)
    ao_vivo = (ap.get('tipo_aposta') or '').strip().lower() == 'live'

    if esp == 'mma':
        if tipo != 'vencedor' or lado not in ('a', 'b'):
            raise NaoSei('mercado', 'MMA: só vencedor da luta')
        eu, ele = jogo['times'][ia if lado == 'a' else ib], jogo['times'][ib if lado == 'a' else ia]
        if eu['venceu'] is True and ele['venceu'] is not True:
            return 'WON', ev, None
        if ele['venceu'] is True and eu['venceu'] is not True:
            return 'LOST', ev, None
        raise NaoSei('sem_dado', 'luta sem vencedor na fonte')

    if tipo in ('1x2', 'empate_anula', 'dupla_chance', 'ambos_marcam'):
        s = placar(jogo, per, True)
        ga, gb = s[ia], s[ib]
        ev += f' reg {ga}-{gb}' + ('' if per == 'jogo' else ' ' + per)
        if tipo == '1x2':
            if lado not in ('a', 'b', 'empate'):
                raise NaoSei('ficha', 'lado ' + str(lado))
            ganhou = (ga > gb) if lado == 'a' else (gb > ga) if lado == 'b' else (ga == gb)
            if not ganhou and lado in ('a', 'b') and esp == 'futebol' and per == 'jogo' and (ga if lado == 'a' else gb) >= 2:
                abriu = liderou_por_2(jogo, ia if lado == 'a' else ib)
                if p.get('regra') == 'pa':
                    if abriu is None:
                        raise NaoSei('regra_casa', 'pagamento antecipado: não deu pra ver se abriu 2 gols')
                    if abriu:
                        return 'WON', ev + ' (abriu 2 gols: pagamento antecipado)', None
                elif p.get('regra') != 'sem_pa' and abriu is not False:       # "sem PA" escrito: perdeu e pronto
                    return 'LOST', ev, 'abriu 2 gols de vantagem e não ganhou: se a casa paga antecipado, é green'
            return ('WON' if ganhou else 'LOST'), ev, None
        if tipo == 'empate_anula':
            if lado not in ('a', 'b'):
                raise NaoSei('ficha', 'lado ' + str(lado))
            if ga == gb:
                return 'VOID', ev, None
            return ('WON' if (ga > gb) == (lado == 'a') else 'LOST'), ev, None
        if tipo == 'dupla_chance':
            ok = {'a_ou_empate': ga >= gb, 'b_ou_empate': gb >= ga, 'a_ou_b': ga != gb}.get(lado)
            if ok is None:
                raise NaoSei('ficha', 'lado ' + str(lado))
            return ('WON' if ok else 'LOST'), ev, None
        if lado not in ('sim', 'nao'):
            raise NaoSei('ficha', 'lado ' + str(lado))
        return ('WON' if (ga > 0 and gb > 0) == (lado == 'sim') else 'LOST'), ev, None

    if tipo == 'vencedor':
        if esp == 'futebol':
            raise NaoSei('mercado', 'futebol: classificação/prorrogação')
        if lado not in ('a', 'b'):
            raise NaoSei('ficha', 'lado ' + str(lado))
        s = placar(jogo, per, so_regulamentar)
        ga, gb = s[ia], s[ib]
        if ga == gb:
            if so_regulamentar:
                return 'LOST', ev, None          # aposta no time só pelo tempo regulamentar: empate perde
            raise NaoSei('regra_casa', 'empate no período/jogo em mercado de 2 lados')
        return ('WON' if (ga > gb) == (lado == 'a') else 'LOST'), ev, None

    padrao = 'gols' if esp in ('futebol', 'nhl') else 'pontos'
    if tipo in ('handicap', 'total'):
        if linha is None:
            raise NaoSei('ficha', tipo + ' sem linha')
        if tipo == 'handicap' and lado not in ('a', 'b'):
            raise NaoSei('ficha', 'handicap sem lado')
        if tipo == 'total' and lado not in ('over', 'under'):
            raise NaoSei('ficha', 'total sem lado')
        if tipo == 'handicap' and ao_vivo:
            raise NaoSei('regra_casa', 'handicap ao vivo depende do placar na hora da aposta')
        de_placar = (met or padrao) == padrao
        if de_placar:
            s = placar(jogo, per, esp == 'futebol' or so_regulamentar)
            f = [(s[0], s[0]), (s[1], s[1])]
        else:
            if per != 'jogo':
                raise NaoSei('mercado', 'estatística por período')
            f = stat_time(jogo, met)
        if tipo == 'handicap':
            meu, outro = (f[ia], f[ib]) if lado == 'a' else (f[ib], f[ia])
            r1, r2 = cmp_handicap(meu[0], outro[1], linha), cmp_handicap(meu[1], outro[0], linha)
            folga = min(abs(meu[0] + linha - outro[1]), abs(meu[1] + linha - outro[0]))
            prova = ev + f' hcp {linha:+g}' + ('' if de_placar else f' {met}')
        else:
            qual = p.get('time')
            if qual == 'a':
                lo, hi = f[ia]
            elif qual == 'b':
                lo, hi = f[ib]
            else:
                lo, hi = f[0][0] + f[1][0], f[0][1] + f[1][1]
            r1, r2 = cmp_total(lo, linha, lado), cmp_total(hi, linha, lado)
            folga = min(abs(lo - linha), abs(hi - linha))
            prova = ev + f' {met or padrao}={lo:g}' + ('' if lo == hi else f'..{hi:g}') + f' {lado} {linha:g}'
        if r1 != r2 or r1 is None:
            raise NaoSei('regra_casa', 'o resultado depende de como a casa conta cartão vermelho')
        ressalva = None
        if not de_placar and folga < FOLGA.get(met, 1.0):
            ressalva = f'{met} a {folga:g} da linha: a contagem da casa pode ser outra'
        return r1, prova, ressalva

    if tipo == 'jogador':
        if linha is None or lado not in ('over', 'under') or not p.get('jog'):
            raise NaoSei('ficha', 'jogador sem linha, lado ou nome')
        if per != 'jogo':
            raise NaoSei('mercado', 'jogador por período')
        v = stat_jogador(jogo, p['jog'], met)
        if v == 'VOID':
            return 'VOID', ev + f" {p['jog']} não jogou", 'jogador fora do jogo: confere se a casa devolveu'
        ressalva = None
        if esp == 'futebol' and met != 'gols' and abs(v - linha) < 1.0:
            ressalva = f'{met} do jogador a {abs(v - linha):g} da linha: a contagem da casa pode ser outra'
        if met in DUPLO:
            nums = numeros_do_duplo(esp, (resumo(jogo, True) or {}).get('jogadores') or [], p['jog'])
            return cmp_total(v, linha, lado), ev + f" {p['jog']} {met.replace('_', '-')}: {'sim' if v else 'não'}" + (f' ({nums})' if nums else ''), ressalva
        return cmp_total(v, linha, lado), ev + f" {p['jog']} {met}={v:g} {lado} {linha:g}", ressalva

    raise NaoSei('mercado', 'tipo ' + str(tipo))

ORDEM_CLASSE = ['fora', 'ficha', 'sem_jogo', 'ambiguo', 'aguarda', 'nao_terminou', 'mercado', 'sem_dado', 'regra_casa', 'erro']


NOME_CURTO = {'WON': 'green', 'LOST': 'red', 'VOID': 'devolvida', 'HALF WON': 'meio green', 'HALF LOST': 'meio red'}

def apura_perna_segura(p, jogo, ia, ap):
    """apura_perna com a trava do hóquei: jogo que foi pra prorrogação ou pênaltis, em aposta cujo resultado muda
    se a casa conta só o tempo regulamentar (o "1x2" de 60 min), sai com ressalva. O texto da aposta costuma vir
    só como "ML" e não diz qual dos dois é (13/11: Ottawa e St. Louis na 1win eram de tempo regulamentar)."""
    st, prova, ress = apura_perna(p, jogo, ia, ap)
    if (jogo['esp'] == 'nhl' and (p.get('per') or 'jogo') == 'jogo' and p.get('tipo') in ('vencedor', 'handicap', 'total')
            and (p.get('met') or 'gols') == 'gols' and not all(len(t['linhas']) == 3 for t in jogo['times'])):
        try:                                     # mais de 3 períodos = prorrogação ou pênaltis; sem os períodos, não dá pra saber
            st_reg = apura_perna(p, jogo, ia, ap, so_regulamentar=True)[0]
        except NaoSei:
            st_reg = None
        if st_reg is None:
            aviso = 'a fonte não trouxe o placar por período: se a aposta era de tempo regulamentar (60 min), confere'
        elif st_reg != st:
            aviso = f'foi pra prorrogação ou pênaltis: se a aposta era de tempo regulamentar (60 min), é {NOME_CURTO.get(st_reg, st_reg)}'
        else:
            aviso = None
        ress = '; '.join(x for x in (ress, aviso) if x) or None
    if p.get('regra') == 'pa' and jogo['esp'] != 'futebol' and st in ('LOST', 'HALF LOST'):
        # PA fora do futebol: a Gurubets paga o hóquei com 3 gols de vantagem (Samuel, 15/11); a 1win não paga PA.
        # O robô ainda não acompanha a vantagem gol a gol fora do futebol: o red sai com ressalva.
        quanto = {'nhl': '3 gols'}.get(jogo['esp'], 'a vantagem que a casa paga')
        ress = '; '.join(x for x in (ress, f'com PA: se o time abriu {quanto} de vantagem, a casa paga antes e é green') if x)
    return st, prova, ress

def junta_pernas(res):
    """res: [(status|None, classe, texto, ressalva)]. Devolve (status|None, classe, texto, ressalvas)."""
    textos = ' || '.join(t for _, _, t, _ in res if t)
    sts = [s for s, _, _, _ in res]
    if len(res) == 1:
        return res[0][0], res[0][1], textos, ([res[0][3]] if res[0][3] else [])
    perdidas = [r for r in res if r[0] == 'LOST']
    if perdidas:                                    # uma perna perdida decide a múltipla
        firmes = [r for r in perdidas if not r[3]]
        return 'LOST', None, textos, ([] if firmes else [r[3] for r in perdidas])
    if None in sts:
        abertas = [c for s, c, _, _ in res if s is None]
        # perna sem placar (outro esporte) não encerra a múltipla enquanto outra perna ainda pode perder: se perder, é red
        vivas = [c for c in abertas if c != 'fora']
        cl = sorted(vivas or abertas, key=lambda c: ORDEM_CLASSE.index(c) if c in ORDEM_CLASSE else 99)[0]
        return None, cl, textos, []
    if any(s in ('HALF WON', 'HALF LOST') for s in sts):
        return None, 'regra_casa', textos + ' (múltipla com meia perna)', []
    ress = [r[3] for r in res if r[3]]
    if all(s == 'VOID' for s in sts):
        return 'VOID', None, textos, ress
    return 'WON', None, textos, ress

def apura_aposta(a, f, casados):
    """Apura todas as pernas da aposta. Devolve dict com status, classe, motivo, ressalvas, os jogos casados
    e, em 'pernas', o resultado de cada perna: (k, status|None, classe|None, jogo|None)."""
    res, jogos, pernas = [], [], []
    lista = f.get('pernas') or []

    def como_de(k):
        j, _, como = casados.get((a['id'], k), (None, None, None))
        return como if j else None
    # múltipla fica no dia do 1º jogo (Samuel, 15/11): perna dias depois, com outra perna casada perto da data, não é data errada
    perto = len(lista) > 1 and any(como_de(k) not in (None, 'data') for k in range(len(lista)))
    for k, p in enumerate(lista):
        if not isinstance(p, dict) or p.get('esp') not in CAM:
            res.append((None, 'fora', 'esporte sem fonte de placar', None))
            pernas.append((k, None, 'fora', None))
            continue
        j, ia, como = casados.get((a['id'], k), (None, None, 'sem_jogo'))
        if not j:
            res.append((None, como or 'sem_jogo', f"não achei o jogo: {p.get('a') or p.get('jog')} x {p.get('b')}", None))
            pernas.append((k, None, como or 'sem_jogo', None))
            continue
        jogos.append((k, j, ia, como))
        try:
            s, ev, ressalva = apura_perna_segura(p, j, ia, a)
            if s is None:
                raise NaoSei('regra_casa', 'meia linha sem regra')
            if como == 'jogador_outro_jogo':
                ressalva = '; '.join(x for x in (ressalva, 'o jogo do jogador não é o que está escrito no evento') if x)
            if como == 'data' and abs((j['dia_brt'] - a['D']).days) > 1 and not (perto and j['dia_brt'] > a['D']):
                ressalva = '; '.join(x for x in (ressalva, f"a data da aposta ({a['data_evento']}) não é a do jogo ({j['dia_brt']})") if x)
            res.append((s, None, ev, ressalva))
            pernas.append((k, s, None, j))
        except NaoSei as e:
            res.append((None, e.classe, f'{rotulo_jogo(j)} → {e.motivo}', None))
            pernas.append((k, None, e.classe, j))
        except Exception:
            res.append((None, 'erro', traceback.format_exc()[-300:].replace('\n', ' / '), None))
            pernas.append((k, None, 'erro', j))
    if not res:
        return {'status': None, 'classe': 'ficha', 'motivo': 'ficha sem pernas', 'ressalvas': [], 'jogos': [], 'pernas': []}
    st, cl, txt, ress = junta_pernas(res)
    duvida = (f.get('duvida') or '').strip()
    if st and duvida and not duvida_do_evento(duvida, lista, pernas):
        ress = ress + ['leitura com dúvida: ' + duvida]
    return {'status': st, 'classe': cl, 'motivo': txt, 'ressalvas': ress, 'jogos': jogos, 'pernas': pernas}


def data_seguinte(a, r):
    """Múltipla que segue viva: as pernas que já acabaram não perderam e as que faltam são de outro dia.
    Devolve a data do próximo jogo (pra aposta passar pra ela) ou None.
    O Samuel planilha a múltipla no dia do 1º jogo (15/11): perdeu ali, é red ali; ganhou, a aposta vai pro dia do jogo seguinte."""
    if r.get('status') or a.get('status') != 'PENDING':
        return None
    pernas = r.get('pernas') or []
    if len(pernas) < 2:
        return None
    feitas = [p for p in pernas if p[1] is not None]
    faltam = [p for p in pernas if p[1] is None]
    if not feitas or not faltam or any(p[1] == 'LOST' for p in feitas):
        return None
    if any(p[2] != 'nao_terminou' or not p[3] for p in faltam):     # perna que o robô não sabe ler (sem jogo, mercado...) trava
        return None
    prox = min(noite_de(p[3]) for p in faltam)                      # o jogo da 0h30 é desta mesma noite: a aposta não muda de dia por ele
    return prox if prox > a['D'] else None


# ------------------------------------------------------------------ banco
def _cab(extra=None):
    h = {'apikey': SB_KEY, 'Authorization': 'Bearer ' + SB_KEY, 'Content-Type': 'application/json'}
    if extra:
        h.update(extra)
    return h

def sb_get(path):
    r = requests.get(f'{SB_URL}/rest/v1/{path}', headers=_cab(), timeout=40)
    r.raise_for_status()
    return r.json()

def sb_todos(path):
    out, off = [], 0
    while True:
        lote = sb_get(f'{path}&limit=1000&offset={off}')
        out += lote
        if len(lote) < 1000:
            return out
        off += 1000

def sb_grava(linhas):
    """Escrita do robô nas tabelas dele (apuracoes aqui; apuracao_avisos e apuracao_divergencias nos avisos). Em apostas, só sb_muda_data."""
    if ENSAIANDO[0]:
        LINHAS_ENSAIO.update({l['aposta_id']: copy.deepcopy(l) for l in linhas})
        return
    for i in range(0, len(linhas), 200):
        r = requests.post(f'{SB_URL}/rest/v1/apuracoes?on_conflict=aposta_id',
                          headers=_cab({'Prefer': 'resolution=merge-duplicates,return=minimal'}),
                          data=json.dumps(linhas[i:i + 200], ensure_ascii=False).encode('utf-8'), timeout=60)
        r.raise_for_status()

def sb_muda_data(a, nova):
    """A única escrita do robô em apostas: a múltipla que segue viva passa pro dia do jogo seguinte (pedido do Samuel, 15/11).
    Só muda se a aposta ainda está pendente e na data que o robô leu; fica no histórico dela como "Robô".
    Devolve False se a aposta mudou no meio do caminho (aí não mexe)."""
    if ENSAIANDO[0]:
        return False
    r = requests.patch(f"{SB_URL}/rest/v1/apostas?id=eq.{a['id']}&status=eq.PENDING&data_evento=eq.{a['data_evento']}",
                       headers=_cab({'Prefer': 'return=representation'}),
                       data=json.dumps({'data_evento': str(nova), 'atualizado_em': iso(agora_utc()), 'atualizado_por': ROBO},
                                       ensure_ascii=False).encode('utf-8'), timeout=30)
    r.raise_for_status()
    if not r.json():
        return False
    try:
        h = requests.post(f'{SB_URL}/rest/v1/historico_apostas', headers=_cab({'Prefer': 'return=minimal'}),
                          data=json.dumps([{'aposta_id': a['id'], 'campo_alterado': 'data_evento', 'valor_anterior': a['data_evento'],
                                            'valor_novo': str(nova), 'alterado_por': ROBO}], ensure_ascii=False).encode('utf-8'), timeout=30)
        h.raise_for_status()
    except Exception:
        log('aviso: a data da múltipla mudou, mas o histórico da aposta não gravou', a['id'][:8], traceback.format_exc()[-200:].replace('\n', ' / '))
    return True

ESPORTES = {'quando': 0.0, 'mapa': {}}

def esportes():
    if time.time() - ESPORTES['quando'] > 3600 or not ESPORTES['mapa']:
        ESPORTES['mapa'] = {e['id']: e['nome'] for e in sb_get('esportes?select=id,nome')}
        ESPORTES['quando'] = time.time()
    return ESPORTES['mapa']

def carrega_apostas(hoje):
    """Apostas com data de -ATRAS a +FRENTE dias (qualquer status) e as pendentes mais velhas, até 15 dias."""
    d0, d1, d15 = hoje - timedelta(days=ATRAS), hoje + timedelta(days=FRENTE), hoje - timedelta(days=15)
    out = sb_todos('apostas?select=id,data_evento,evento,mercado,entrada,tipo_aposta,status,odd,esporte_id,criado_em'
                   f'&or=(and(data_evento.gte.{d0},data_evento.lte.{d1}),and(status.eq.PENDING,data_evento.gte.{d15},data_evento.lt.{d0}))'
                   '&order=data_evento.asc,id.asc')
    mapa, bons = esportes(), []
    for a in out:
        if a['id'] in PULAR or not a.get('data_evento'):
            continue
        a['esporte'] = mapa.get(a.get('esporte_id')) or '(sem esporte)'
        a['D'], a['criada'] = date.fromisoformat(a['data_evento']), de_iso(a.get('criado_em'))
        bons.append(a)
    return bons

LINHAS_ENSAIO = {}       # as linhas do ensaio da segunda fonte, por cima das do banco

def carrega_linhas(ids):
    out = {}
    for i in range(0, len(ids), 120):
        for l in sb_get('apuracoes?select=*&aposta_id=in.(' + ','.join(ids[i:i + 120]) + ')'):
            out[l['aposta_id']] = l
    if ENSAIANDO[0]:
        for i in ids:
            l = LINHAS_ENSAIO.get(i)
            if l and (i not in out or out[i].get('texto_hash') == l.get('texto_hash')):
                out[i] = copy.deepcopy(l)
    return out

def resumo_txt(a):
    return hashlib.md5('|'.join(str(a.get(k) or '') for k in
                                ('evento', 'mercado', 'entrada', 'tipo_aposta', 'esporte', 'data_evento')).encode('utf-8')).hexdigest()

COLUNAS = ('aposta_id', 'texto_hash', 'ficha', 'ficha_em', 'jogos', 'inicio', 'status_proposto', 'classe', 'motivo', 'fecharia',
           'proposto_em', 'status_na_hora', 'tentativas', 'proxima_em', 'final', 'visto_em')

def linha_nova(aposta_id, h, agora, **kw):
    l = {c: None for c in COLUNAS}
    l.update(aposta_id=aposta_id, texto_hash=h, fecharia=False, tentativas=0, final=False, visto_em=iso(agora))
    l.update(kw)
    return l


# ------------------------------------------------------------------ casar e agendar
JA_PERGUNTEI = set()      # (aposta, perna, texto) que o modelo já tentou casar nesta execução
JA_ADIANTE = set()        # (aposta, perna, texto) que já procurou o jogo nos dias seguintes

def acha_jogo_adiante(p, D, fem):
    """A data da aposta pode estar errada (registrada antes do jogo): procura o mesmo confronto nos 7 dias seguintes.
    Só vale com os dois times e se existir um jogo só."""
    a, b = norm(p.get('a')), norm(p.get('b'))
    if not (a and b):
        return None, None
    achados = {}
    for dd in range(2, 8):
        if not tem_fonte(p['esp'], D + timedelta(days=dd), vizinho=True):
            continue
        for j in jogos_do_dia(p['esp'], D + timedelta(days=dd)):
            if p['esp'] == 'futebol' and eh_fem(j) != bool(fem):
                continue
            t0, t1 = j['times']
            d = min(sim_time(a, t0), sim_time(b, t1))
            i = min(sim_time(a, t1), sim_time(b, t0))
            s, ia = (d, 0) if d >= i else (i, 1)
            if s >= 0.86:
                achados[j['id']] = (j, ia)
    return list(achados.values())[0] if len(achados) == 1 else (None, None)

def longe(g, D):
    """O jogo guardado da perna ficou a mais de 1 dia da data da aposta (a múltipla passou pro dia do jogo seguinte):
    pelo nome não acharia mais; reaproveita o casamento."""
    ini = de_iso(g.get('inicio'))
    return bool(ini) and abs((ini.astimezone(BRT).date() - D).days) > 1

def casa_lote(cli, vez, linhas):
    """Casa cada perna das apostas da vez com um jogo. Devolve {(aposta_id, k): (jogo|None, ia, como|motivo)}."""
    casados, pendentes, so_nome = {}, [], []
    for a in vez:
        l, criada = linhas[a['id']], a.get('criada')
        f = l.get('ficha') or {}
        guardados = {g.get('k'): g for g in (l.get('jogos') or []) if isinstance(g, dict) and g.get('id')
                     and (g.get('como') in ('modelo', 'data') or longe(g, a['D']))}
        fem_ap = a['esporte'] == 'Futebol Feminino'
        for k, p in enumerate(f.get('pernas') or []):
            if not isinstance(p, dict) or p.get('esp') not in CAM:
                continue
            chave = (a['id'], k)
            try:
                g = guardados.get(k)
                if g and g.get('dia_espn') and not tem_fonte(p['esp'], date.fromisoformat(g['dia_espn'])):
                    g = None                            # o jogo guardado é da fonte que está fora
                if not g and not tem_fonte(p['esp'], a['D']):
                    casados[chave] = (None, None, 'aguarda')       # esporte (ou dia) sem fonte agora: a perna espera
                    continue
                if g:                                   # esta perna já foi casada antes (pelo modelo ou pela busca adiante): reaproveita
                    lista = jogos_do_dia(p['esp'], date.fromisoformat(g['dia_espn'])) if g.get('dia_espn') else candidatos(p['esp'], a['D'])
                    j = next((x for x in lista if x['id'] == str(g.get('id'))), None)
                    if j:
                        casados[chave] = (j, int(g.get('ia') or 0), g.get('como'))
                        continue
                if p.get('a') or p.get('b'):
                    j, ia, motivo = acha_jogo(p, a['D'], fem_ap or bool(p.get('fem')), criada)
                    if not j and p.get('a') and p.get('b') and (a['id'], k, l['texto_hash']) not in JA_ADIANTE:
                        JA_ADIANTE.add((a['id'], k, l['texto_hash']))
                        j2, ia2 = acha_jogo_adiante(p, a['D'], fem_ap or bool(p.get('fem')))
                        if j2:
                            casados[chave] = (j2, ia2, 'data')
                            continue
                    if j:
                        casados[chave] = (j, ia, 'nome')
                    elif p.get('tipo') == 'jogador' and p.get('jog') and p['esp'] in ('nba', 'nhl', 'nfl'):
                        j, ia, motivo = acha_jogo_do_jogador(p, a['D'], criada)
                        casados[chave] = (j, ia, 'jogador_outro_jogo') if j else (None, None, motivo)
                    elif (a['id'], k, l['texto_hash']) not in JA_PERGUNTEI:
                        pendentes.append((chave, p, a, a['D']))
                    else:
                        casados[chave] = (None, None, motivo or 'sem_jogo')
                elif p.get('tipo') == 'jogador' and p.get('jog'):
                    so_nome.append((chave, p, a))           # sem time no texto: fica pro fim, quando já se sabe onde os outros jogam
                else:
                    casados[chave] = (None, None, 'sem_jogo')
            except Exception:
                log('ERRO ao casar', a['id'][:8], traceback.format_exc()[-400:].replace('\n', ' / '))
    if pendentes:
        extra = casa_pelo_modelo(cli, pendentes)
        for chave, p, a, D in pendentes:
            JA_PERGUNTEI.add((chave[0], chave[1], linhas[chave[0]]['texto_hash']))
            j, ia = extra.get(chave) or (None, None)
            if j and prioridade(j, D, a.get('criada')) == 3 and not (p.get('a') and p.get('b')):
                j = None                                # um time só, e o jogo já tinha acabado quando a aposta foi feita
            casados[chave] = (j, ia, 'modelo') if j else (None, None, 'sem_jogo')
    onde = onde_jogam(linhas, casados) if so_nome else {}
    for chave, p, a in so_nome:
        try:
            j = jogo_da_noite(p, a['D'], a.get('criada'), onde)
            if j and j['completo']:                     # o jogo acabou e o jogador não está nele: a outra aposta dizia o jogo errado
                r = resumo(j, True)
                j = None if r and r['jogadores'] and not acha_jogador(p['jog'], r['jogadores']) else j
            if j:
                casados[chave] = (j, 0, 'noite')
            else:
                j, ia, motivo = acha_jogo_do_jogador(p, a['D'], a.get('criada'))
                casados[chave] = (j, ia, 'jogador') if j else (None, None, motivo)
        except Exception:
            log('ERRO ao casar', a['id'][:8], traceback.format_exc()[-400:].replace('\n', ' / '))
    return casados

DUR = {'futebol': 115, 'nba': 150, 'nhl': 165, 'nfl': 200, 'mma': 30}      # minutos do início ao fim, em geral
PARADO = ('STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_ABANDONED', 'STATUS_SUSPENDED', 'STATUS_DELAYED')

def agenda(r, a, agora, hoje, tentativas):
    """(final, proxima_em): se o robô desiste desta aposta ou quando olha de novo."""
    cl, D = r['classe'], a['D']
    if r['status'] or cl in ('fora', 'mercado', 'ficha', 'ambiguo', 'regra_casa'):
        return True, None
    if cl == 'nao_terminou':
        ultimo = max([j['dia_brt'] for _, j, _, _ in r['jogos']] + [D])       # o prazo conta do dia do jogo, não da data da aposta
        if hoje > ultimo + timedelta(days=3):
            return True, None
        ts = []
        for _, j, _, _ in r['jogos']:
            if j['completo']:
                continue
            fim = j['utc'] + timedelta(minutes=DUR.get(j['esp'], 120))
            if j['status'] in PARADO:
                ts.append(agora + timedelta(hours=6))
            elif fim > agora:
                ts.append(fim)
            elif agora - fim > timedelta(hours=6):
                ts.append(agora + timedelta(hours=1))
            else:
                ts.append(agora + timedelta(minutes=5))
        return False, (min(ts) if ts else agora + timedelta(minutes=10))
    if cl == 'aguarda':
        return (True, None) if hoje > D + timedelta(days=2) else (False, agora + timedelta(minutes=30))
    if cl == 'sem_jogo':
        return (True, None) if hoje > D + timedelta(days=1) else (False, agora + timedelta(hours=3))
    if cl == 'sem_dado':
        if hoje > D + timedelta(days=2):
            return True, None
        # o jogo acabou agora e a fonte ainda está fechando os números dos jogadores: olha de novo logo, não em meia hora
        agorinha = any(j['completo'] and j.get('fim_visto') and agora - j['fim_visto'] <= timedelta(minutes=25) for _, j, _, _ in r['jogos'])
        return False, agora + timedelta(minutes=4 if agorinha else 30)
    return (True, None) if tentativas >= 6 else (False, agora + timedelta(minutes=30))

def nome_time(t):
    return (t['nomes'] or ['?'])[0]

def atualiza(l, a, r, agora, hoje):
    """Passa o resultado da tentativa pra linha da aposta."""
    tent = (l.get('tentativas') or 0) + 1
    final, prox = agenda(r, a, agora, hoje, tent)
    cl = r['classe']
    if r['status']:
        cl = 'conferir' if r['ressalvas'] else 'apurou'
    elif cl == 'aguarda' and final:
        cl = 'sem_jogo'
    motivo = (r['motivo'] or '') + ((' | ressalva: ' + '; '.join(r['ressalvas'])) if r['ressalvas'] else '')
    jogos = []
    st_perna = {k: s for k, s, _, _ in (r.get('pernas') or [])}    # resultado de cada perna (múltipla que segue viva)
    for k, j, ia, como in r['jogos']:
        t0, t1 = j['times']
        casa, fora = (t0, t1) if t0['casa'] else (t1, t0)
        jogos.append({'k': k, 'id': j['id'], 'ia': ia, 'como': como, 'esp': j['esp'], 'casa': nome_time(casa), 'fora': nome_time(fora),
                      'inicio': iso(j['utc']), 'situacao': j['status'], 'dia_espn': str(j['dia_espn']), 'st': st_perna.get(k)})
    abertos = [j['utc'] for k, j, _, _ in r['jogos'] if st_perna.get(k) is None] or [j['utc'] for _, j, _, _ in r['jogos']]
    l.update(jogos=jogos or None, inicio=iso(min(abertos)) if abertos else None,     # início do próximo jogo que ainda conta
             status_proposto=r['status'], classe=cl, motivo=motivo[:1500], fecharia=bool(r['status'] and not r['ressalvas']),
             proposto_em=iso(agora) if r['status'] else None, status_na_hora=a['status'] if r['status'] else None,
             tentativas=tent, proxima_em=iso(prox), final=final, visto_em=iso(agora))
    return l


# ------------------------------------------------------------------ ciclo
def da_hl(g):
    return str((g or {}).get('id') or '').startswith('hl')

def olha_agora(a, l):
    """Dá pra olhar esta aposta neste ciclo? Com a ESPN fora, a Highlightly responde por futebol e NBA, e só pra aposta em
    aberto: a cota de consultas é curta."""
    if not (hl_ativa() and fonte_fora()):
        return True
    pernas = [p for p in ((l.get('ficha') or {}).get('pernas') or []) if isinstance(p, dict) and p.get('esp') in CAM]
    return not pernas or (a['status'] == 'PENDING' and any(hl_pode(p['esp'], a['D']) for p in pernas))

def troca_de_fonte(a, l):
    """O jogo desta aposta foi achado na ESPN, que caiu: acha de novo na Highlightly, sem esperar a hora marcada."""
    return (hl_ativa() and bool(fonte_fora()) and a['status'] == 'PENDING'
            and any(not da_hl(g) and hl_pode(g.get('esp'), a['D']) for g in (l.get('jogos') or []) if isinstance(g, dict)))

def hl_acompanha(aps, linhas):
    """Relê o placar dos jogos da Highlightly que interessam: os das apostas em aberto que o robô ainda não resolveu, os que têm
    mensagem aberta no grupo e já deviam ter acabado e, na NBA, a rodada inteira (é o mesmo pedido, e serve pra aposta de jogador
    que não diz o jogo). Quem decide a hora de ler é a cota."""
    if not hl_ativa():
        return
    agora = agora_utc()
    jogos, com_jogador = {e: {} for e in highlightly.HOST}, set()
    for a in aps:
        l = linhas.get(a['id']) or {}
        aberta = a['status'] == 'PENDING' and not l.get('status_proposto')
        for g in (l.get('jogos') or []):
            if not isinstance(g, dict) or not da_hl(g) or g.get('esp') not in jogos or not g.get('dia_espn'):
                continue
            dia, ini = date.fromisoformat(g['dia_espn']), de_iso(g.get('inicio'))
            if not HL.jogo(g['esp'], g['id']) and ini and -8 <= (ini - agora).total_seconds() / 3600 <= 20 and hl_pode(g['esp'], dia):
                HL.lista(g['esp'], dia)                # o robô reiniciou: a lista do dia volta uma vez
            j = HL.jogo(g['esp'], g['id'])
            if not j:
                continue
            aberto = (MEM.get(f"jogo:{g['esp']}:{g['id']}") or {}).get('estado') == 'vivo'
            if aberta or (aberto and agora >= j['utc'] + timedelta(minutes=highlightly.DUR[g['esp']])):
                jogos[g['esp']][j['id']] = j
            if aberta and PARCIAIS in ('ensaio', 'ligado') and pernas_de_jogador(l, g['esp'], g['id']):
                com_jogador.add(j['id'])
        if aberta and any(isinstance(p, dict) and p.get('esp') == 'nba' for p in ((l.get('ficha') or {}).get('pernas') or [])):
            D = date.fromisoformat(a['data_evento'])
            for dia in (D - timedelta(days=1), D):
                if HL.tem('nba', dia):
                    jogos['nba'].update({j['id']: j for j in HL.lista('nba', dia) or [] if prioridade(j, D) <= 1})
    HL.com_jogador = com_jogador
    for esp, js in jogos.items():
        if js:
            HL.acompanha(esp, list(js.values()))

def curto(s, n):
    s = re.sub(r'\s+', ' ', str(s or ''))
    return s if len(s) <= n else s[:n - 1] + '…'

# as palavras das entradas de jogador, encurtadas só quando o texto não cabe: 40% das entradas da NBA passavam de 70 letras e saíam cortadas
_EST = r'(?:pts|reb|ast|roubos?|bloqueios?|tocos?|triplos?|cestas?|tr[êe]s)\b'
CURTAS = [(re.compile(r'\b(?:pontos|points)\b', re.I), 'pts'), (re.compile(r'\b(?:rebotes|rebounds)\b', re.I), 'reb'),
          (re.compile(r'\b(?:assist[êe]ncias|assists)\b', re.I), 'ast')]
SINAIS = [(re.compile(r'\b(?:acima|mais)\s+(?:de\s+)?(?=\d+(?:[.,]\d+)?\s*' + _EST + ')', re.I), '+'),
          (re.compile(r'\b(?:abaixo|menos)\s+(?:de\s+)?(?=\d+(?:[.,]\d+)?\s*' + _EST + ')', re.I), '-')]
NOME_NA_PERNA = re.compile(r'((?!(?:acima|mais|abaixo|menos)\b)[^\W\d_][^\d+,]*?)\s+(?=(?:acima|mais|abaixo|menos|dupl[oa]|double|tripl[oea])\b|[+\-]?\d)', re.I)
SO_ESTATISTICA = re.compile(_EST, re.I)
OUTRA_DELE = re.compile(r'(?:(?:acima|mais|abaixo|menos)\s+(?:de\s+)?)?\d+(?:[.,]\d+)?\+?\s*' + _EST, re.I)

def enxuta(s, n):
    """A entrada em até n letras. A que não cabe sai encurtada: 'Pontos' vira 'pts', o jogador repetido nas pernas seguidas aparece uma vez
    e, se ainda for preciso, 'Acima 17.5 pts' vira '+17.5 pts'. Só corta com … o que passar de n + 30."""
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    if len(s) <= n:
        return s
    for rx, v in CURTAS:
        s = rx.sub(v, s)
    partes, dono = [], None
    for x in s.split(' + '):
        m = NOME_NA_PERNA.match(x)
        quem = norm_p(m.group(1)) if m else None
        if m:                                             # o nome repetido dentro da mesma perna: 'Ja Morant 10+ ast, Ja Morant Double Double'
            x = m.group(0) + re.sub(', ' + re.escape(m.group(1)) + r'\s+', ', ', x[m.end():])
        if dono and (quem == dono or OUTRA_DELE.match(x)):
            partes[-1] += ', ' + (x[m.end():] if quem else x)
        else:
            partes.append(x)
            if quem or not SO_ESTATISTICA.match(x):       # 'Roubos + Bloqueios' é uma estatística só: segue do mesmo jogador
                dono = quem
    s = ' + '.join(partes)
    if len(s) > n:
        for rx, v in SINAIS:
            s = rx.sub(v, s)
    return curto(s, n + 30)

def ciclo(cli):
    agora = agora_utc()
    hoje = agora.astimezone(BRT).date()
    PLACARES.clear()
    req0, uso0 = N_REQ[0], [USO['ficha'][2], USO['casa'][2]]
    apostas = carrega_apostas(hoje)
    linhas = carrega_linhas([a['id'] for a in apostas]) if apostas else {}
    acerta_linhas(apostas, linhas)
    gravar = {}

    # 1) ficha de quem ainda não tem (ou mudou de texto)
    pedir, fora = [], 0
    for a in apostas:
        h = resumo_txt(a)
        l = linhas.get(a['id'])
        if l and l.get('texto_hash') == h:
            continue
        if a['esporte'] not in ROTULO:
            linhas[a['id']] = gravar[a['id']] = linha_nova(a['id'], h, agora, classe='fora', motivo='esporte sem fonte de placar', final=True)
            fora += 1
        else:
            pedir.append((a, h))
    pedir = [] if ENSAIANDO[0] else pedir[:MAX_FICHAS]
    feitas = 0
    if pedir:
        for n, (a, _) in enumerate(pedir):
            a['n'] = n
        fichas = faz_fichas(cli, [a for a, _ in pedir])
        for a, h in pedir:
            f = fichas.get(a['n'])
            if f and isinstance(f.get('pernas'), list):
                linhas[a['id']] = gravar[a['id']] = linha_nova(
                    a['id'], h, agora, ficha=acerta_ficha({'pernas': f['pernas'], 'duvida': str(f.get('duvida') or '')}, a), ficha_em=iso(agora))
                feitas += 1

    # 2) apura quem está na vez (jogo do dia ou de antes, e hora de olhar)
    limite = hoje + timedelta(days=1)
    vez = []
    for a in apostas:
        l = linhas.get(a['id'])
        if not l or l.get('final') or not l.get('ficha') or a['D'] > limite or l.get('texto_hash') != resumo_txt(a):
            continue
        px = de_iso(l.get('proxima_em'))
        if px and px > agora and a['id'] not in URGENTE and not troca_de_fonte(a, l):
            continue
        vez.append(a)
    adiadas = 0
    if hl_ativa():
        if vez and not em_pausa():                  # a ESPN voltou? pergunta uma vez por pausa, com ou sem a segunda fonte
            espn(f"{ESPN}/{CAM['nba']}/scoreboard?dates={hoje.strftime('%Y%m%d')}&limit=900")
        hl_acompanha(apostas, linhas)
        boas = [a for a in vez if olha_agora(a, linhas[a['id']])]
        adiadas, vez = len(vez) - len(boas), boas
    elif vez and em_pausa():                        # placar fora: nem tenta; cada aposta fica como está e volta quando a pausa acabar
        adiadas, vez = len(vez), []
    mudo0 = MUDO[0]
    ja0 = (set(JA_PERGUNTEI), set(JA_ADIANTE))
    casados = casa_lote(cli, vez, linhas) if vez else {}
    mudo_casar = MUDO[0] > mudo0
    propostas = movidas = 0
    for a in vez:
        l = linhas[a['id']]
        mudo1 = MUDO[0]
        try:
            r = apura_aposta(a, l['ficha'], casados)
        except Exception:
            r = {'status': None, 'classe': 'erro', 'motivo': traceback.format_exc()[-300:].replace('\n', ' / '), 'ressalvas': [], 'jogos': []}
        if (mudo_casar or MUDO[0] > mudo1) and not r['status']:
            adiadas += 1                            # a fonte falhou neste ciclo: "não achei o jogo" pode ser só isso; a linha fica como estava
            continue
        atualiza(l, a, r, agora, hoje)
        gravar[a['id']] = l
        nova = data_seguinte(a, r) if MULTIPLA_DATA and not ENSAIANDO[0] else None
        if nova:
            try:
                velha = a['data_evento']
                if sb_muda_data(a, nova):
                    a['data_evento'], a['D'] = str(nova), nova
                    l['texto_hash'] = resumo_txt(a)          # mesma aposta: a ficha e os jogos casados continuam valendo
                    movidas += 1
                    log(f"DATA {a['id'][:8]} {velha} → {nova} | {curto(a.get('evento'), 30)} ~ {curto(a.get('entrada'), 60)} | "
                        f"as pernas que acabaram não perderam; falta jogo em {nova}")
                else:
                    log(f"aviso: {a['id'][:8]} mudou no banco enquanto o robô olhava; a data fica como está")
            except Exception:
                log('ERRO ao mudar a data da múltipla', a['id'][:8], traceback.format_exc()[-300:].replace('\n', ' / '))
        if r['status']:
            propostas += 1
            igual = '' if a['status'] == 'PENDING' else (' = marcação' if a['status'] == r['status'] else ' ≠ MARCAÇÃO')
            log(f"PROPOSTA {a['id'][:8]} {a['data_evento']} {a['esporte']} | {curto(a.get('evento'), 40)} ~ {curto(a.get('entrada'), 60)} | "
                f"robô {r['status']} ({l['classe']}) | aposta {a['status']}{igual} | {curto(l['motivo'], 220)}")

    if mudo_casar:                                  # o que o robô "já tentou" com a fonte fora não conta: tenta de novo quando ela voltar
        JA_PERGUNTEI.intersection_update(ja0[0])
        JA_ADIANTE.intersection_update(ja0[1])
    URGENTE.clear()
    if gravar:
        sb_grava(list(gravar.values()))
    abertas = sum(1 for a in apostas if (linhas.get(a['id']) or {}).get('ficha') and not (linhas.get(a['id']) or {}).get('final'))
    fora_txt = ''
    if fonte_fora():
        fora_txt = f" | placar fora desde {fonte_fora().astimezone(BRT).strftime('%H:%M')} ({FONTE['motivo']}): {adiadas} adiada(s)"
    if hl_ativa():
        fora_txt += f' | highlightly: {HL.situacao()}'
    log(f"ciclo {agora.astimezone(BRT).strftime('%d/%m %H:%M')} | apostas na janela {len(apostas)} | fichas novas {feitas} | sem fonte {fora} | "
        f"na vez {len(vez)} | propostas {propostas} | datas mudadas {movidas} | abertas {abertas} | placar {N_REQ[0] - req0} pedidos | "
        f"modelo {USO['ficha'][2] - uso0[0]}+{USO['casa'][2] - uso0[1]} chamadas{fora_txt}")
    return {'apostas': len(apostas), 'fichas': feitas, 'vez': len(vez), 'propostas': propostas, 'movidas': movidas, 'gravadas': len(gravar)}


# ------------------------------------------------------------------ avisos no Telegram
TG_TOKEN = os.environ.get('TELEGRAM_TOKEN', '')
TG_CHAT = os.environ.get('TELEGRAM_CHAT', '')
TG_MODO = os.environ.get('AP_TELEGRAM', 'desligado').strip().lower()     # desligado | ensaio (só escreve no log) | ligado
TG_DESDE = de_iso(os.environ.get('AP_TELEGRAM_DESDE', ''))               # em ensaio: passa a mandar de verdade a partir desta hora
AVISOS = int(os.environ.get('AP_AVISOS', '120') or 120)                  # segundos entre uma olhada e outra nos jogos ao vivo
FECHAMENTO = os.environ.get('AP_FECHAMENTO', 'ligado').strip().lower() != 'desligado'      # o fechamento de ontem, às 7h
DIVERGENCIAS = os.environ.get('AP_DIVERGENCIAS', 'ligado').strip().lower() != 'desligado'  # a lista das marcadas diferente do placar, às 7h
TETO_HORA = 90                                                          # mensagens novas por hora, no máximo (trava contra enxurrada)
MEM = {}            # chave -> {'msg_id', 'texto', 'estado', 'quando'}; em modo ligado também vai pra tabela apuracao_avisos
MEM_OK = [False]    # já carregou da tabela?
ENVIOS = []         # horários das mensagens novas (pra trava)
PAINEL_LOG = [0.0]  # no ensaio da segunda fonte, o painel inteiro vai pro log de meia em meia hora; o resto, só a primeira linha
URGENTE = set()     # apostas pra apurar já: o jogo acabou de terminar
SEMANA = ('seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom')

def tg_vivo():
    return not ENSAIANDO[0] and bool(TG_TOKEN and TG_CHAT) and (TG_MODO == 'ligado' or (TG_MODO == 'ensaio' and TG_DESDE is not None and agora_utc() >= TG_DESDE))

def silencio():
    """Das 23h às 7h (Brasília) nenhuma mensagem toca; o resultado chega do mesmo jeito, sem som."""
    h = agora_utc().astimezone(BRT).hour
    return h >= 23 or h < 7

def tg(metodo, **campos):
    """Chamada ao Telegram. O erro nunca carrega o endereço (que tem o token)."""
    try:
        r = requests.post(f'https://api.telegram.org/bot{TG_TOKEN}/{metodo}', json=campos, timeout=20)
        j = r.json()
    except Exception as e:
        raise RuntimeError(f'telegram {metodo}: {type(e).__name__}') from None
    if not j.get('ok'):
        raise RuntimeError(f"telegram {metodo}: {j.get('error_code')} {j.get('description')}")
    return j.get('result')

def av_carrega():
    """Na primeira olhada em modo ligado: esquece o que era ensaio e pega da tabela o que já foi mandado."""
    if MEM_OK[0] or not tg_vivo():
        return
    MEM.clear()
    desde = iso(agora_utc() - timedelta(days=3))
    for l in sb_get(f'apuracao_avisos?select=chave,msg_id,texto,estado,dados,atualizado_em&atualizado_em=gte.{desde}&chat_id=eq.{TG_CHAT}'):
        MEM[l['chave']] = {'msg_id': l.get('msg_id'), 'texto': l.get('texto'), 'estado': l.get('estado'), 'quando': de_iso(l.get('atualizado_em')),
                           'fixado': bool((l.get('dados') or {}).get('fixado'))}
    MEM_OK[0] = True

def av_guarda(chave, **campos):
    e = MEM.setdefault(chave, {'msg_id': None, 'texto': None, 'estado': None, 'quando': None})
    e.update(campos)
    e['quando'] = agora_utc()
    if tg_vivo():
        try:
            r = requests.post(f'{SB_URL}/rest/v1/apuracao_avisos?on_conflict=chave',
                              headers=_cab({'Prefer': 'resolution=merge-duplicates,return=minimal'}),
                              data=json.dumps([{'chave': chave, 'chat_id': int(TG_CHAT), 'msg_id': e['msg_id'], 'texto': e['texto'],
                                                'estado': e['estado'], 'dados': ({'fixado': True} if e.get('fixado') else None),
                                                'atualizado_em': iso(e['quando'])}], ensure_ascii=False).encode('utf-8'), timeout=30)
            r.raise_for_status()
        except Exception as ex:
            log('ERRO ao guardar aviso', chave, type(ex).__name__)

def av_manda(chave, texto, estado, novo=False, avisa=False, responde=None):
    """Manda ou edita a mensagem da chave. Em ensaio só escreve no log. Devolve True se mudou algo."""
    e = MEM.get(chave) or {}
    if not novo and e.get('texto') == texto and e.get('estado') == estado:
        return False
    vivo = tg_vivo()
    if not vivo:
        nova = novo or not e.get('msg_id')
        curta = ENSAIANDO[0] and not nova and not (chave.startswith('painel:') and time.time() - PAINEL_LOG[0] > 1800)
        if chave.startswith('painel:') and not curta:
            PAINEL_LOG[0] = time.time()
        log(f"ENSAIO [{chave}] {'NOVA' if nova else 'edita'}{' (com aviso)' if avisa else ''}:" + (' ' + texto.split('\n')[0] if curta else '\n' + texto))
        av_guarda(chave, texto=texto, estado=estado, msg_id=e.get('msg_id') or (-1 if not novo else -2))
        return True
    try:
        if e.get('msg_id') and e['msg_id'] > 0 and not novo:
            if e.get('texto') != texto:
                try:
                    tg('editMessageText', chat_id=TG_CHAT, message_id=e['msg_id'], text=texto)
                except RuntimeError as ex:
                    if 'not modified' not in str(ex):
                        raise
            av_guarda(chave, texto=texto, estado=estado)
            return True
        agora = time.time()
        ENVIOS[:] = [t for t in ENVIOS if agora - t < 3600]
        if len(ENVIOS) >= TETO_HORA:
            log('TRAVA: passou de', TETO_HORA, 'mensagens novas em 1h; não mandei', chave)
            return False
        campos = {'chat_id': TG_CHAT, 'text': texto, 'disable_notification': not (avisa and not silencio())}
        if responde and responde > 0:
            campos['reply_to_message_id'] = responde
            campos['allow_sending_without_reply'] = True
        ENVIOS.append(agora)
        m = tg('sendMessage', **campos)
        time.sleep(0.4)
        av_guarda(chave, texto=texto, estado=estado, msg_id=int(m['message_id']))
        return True
    except Exception as ex:
        log('ERRO no Telegram', chave, str(ex)[:200])
        return False

def n2(x):
    s = f'{abs(x):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return s

def din(x, moeda, sinal=False):
    pre = 'US$ ' if moeda == 'USD' else 'R$ '
    return pre + (('+' if x >= 0 else '-') if sinal else ('-' if x < 0 else '')) + n2(x)

def uni(x, sinal=False):
    return (('+' if x >= 0 else '-') if sinal else ('-' if x < 0 else '')) + n2(x) + 'u'

def fl(v):
    try:
        return float(v or 0)
    except Exception:
        return 0.0

def previsto(a, st):
    """Lucro que a aposta teria com o resultado st: (unidades, dinheiro)."""
    odd, u = fl(a.get('odd')), fl(a.get('stake_unidades'))
    d = fl(a.get('stake_usd')) if a.get('moeda') == 'USD' else fl(a.get('stake_reais'))
    k = {'WON': odd - 1, 'HALF WON': (odd - 1) / 2, 'VOID': 0.0, 'HALF LOST': -0.5, 'LOST': -1.0}.get(st)
    return (None, None) if k is None else (u * k, d * k)

BOLA = {'WON': '🟢', 'HALF WON': '🟢', 'LOST': '🔴', 'HALF LOST': '🔴', 'VOID': '⚪'}
NA_FILA = {'WON': 0, 'HALF WON': 1, 'VOID': 3, 'HALF LOST': 4, 'LOST': 5}      # a ordem na mensagem do jogo que acabou; sem resultado, no meio (2)
NOME_ST = {'WON': 'green', 'HALF WON': 'meio green', 'LOST': 'red', 'HALF LOST': 'meio red', 'VOID': 'devolvida'}
ICONE = {'futebol': '⚽', 'nba': '🏀', 'nhl': '🏒', 'nfl': '🏈', 'mma': '🥊'}
POR_QUE = {'fora': '', 'sem_jogo': 'não achei o jogo', 'mercado': 'mercado que o robô ainda não lê', 'regra_casa': 'depende da regra da casa',
           'ambiguo': 'mais de um jogo possível', 'ficha': 'não consegui ler a aposta', 'erro': 'erro na apuração',
           'nao_terminou': 'o jogo não fechou no placar', 'sem_dado': 'o placar não trouxe a estatística'}
ESPERA = {'sem_jogo': 'ainda procurando o jogo', 'nao_terminou': 'esperando o fim do jogo', 'aguarda': 'esperando o fim do jogo',
          'sem_dado': 'esperando a estatística do jogo'}
MULTI = ('dupla', 'tripla', 'multipla', 'múltipla', 'combinada')
TETO_MSG = 3800     # o Telegram aceita 4096 por mensagem

def nome_aposta(a, valor=False):
    """Evento, entrada, odd e casa numa linha curta; com valor=True, o valor apostado (R$ ou US$) antes da casa."""
    ev, en = curto(a.get('evento'), 36), enxuta(a.get('entrada'), 48)
    odd = f" @{fl(a.get('odd')):.2f}".replace('.', ',') if a.get('odd') else ''
    casa = ' · '.join(x for x in ((stake_txt(a) if valor else ''), casa_de(a)) if x)
    casa = f' · {casa}' if casa else ''
    if not en or en.lower() == ev.lower():
        return ev + odd + casa
    if not ev:
        return en + odd + casa
    return f"{ev}{': ' if ev.lower() in MULTI else ' · '}{en}{odd}{casa}"

def quando_txt(ini, brt):
    q = ini.astimezone(BRT)
    dias = (q.date() - brt.date()).days
    dia_txt = 'hoje' if dias == 0 else 'amanhã' if dias == 1 else f"{SEMANA[q.weekday()]} {q.strftime('%d/%m')}"
    return f"{dia_txt} às {q.strftime('%H:%M')}"

def situacao(l, brt):
    """Como está uma aposta sem baixa: ('robo' | 'revisar' | 'mao' | 'espera', texto)."""
    st = l.get('status_proposto')
    if st:
        if l.get('classe') == 'conferir':
            motivo = l.get('motivo') or ''
            porque = motivo.split('ressalva: ')[-1] if 'ressalva: ' in motivo else ''
            return 'revisar', f"robô: {NOME_ST.get(st, st)}" + (f" · {curto(porque, 110)}" if porque else '')
        return 'robo', f"robô: {NOME_ST.get(st, st)}"
    if not l or l.get('final'):
        return 'mao', POR_QUE.get(l.get('classe'), 'sem apuração automática')
    ini = de_iso(l.get('inicio'))
    if ini and ini > agora_utc():
        return 'espera', 'jogo ' + quando_txt(ini, brt)
    return 'espera', ESPERA.get(l.get('classe'), 'esperando o resultado')

def junta_secoes(p, secoes, fim=()):
    """Põe as listas no texto sem passar do tamanho de uma mensagem: corta linha inteira e diz quantas ficaram de fora."""
    cheias = [(t, lista) for t, lista in secoes if lista]
    for n, (titulo, lista) in enumerate(cheias):
        p += ['', titulo]
        reserva = sum(len(t) + 20 for t, _ in cheias[n + 1:]) + sum(len(x) + 1 for x in fim)
        postas = 0
        for linha in lista[:12]:
            if sum(len(x) + 1 for x in p) + len(linha) + 1 + reserva > TETO_MSG:
                break
            p.append(linha)
            postas += 1
        if postas < len(lista):
            p.append(f'e mais {len(lista) - postas}')
    return p + list(fim)

def texto_fechamento(ontem, brt, aps, linhas):
    """O fechamento do dia anterior: como está, o que revisar e quantas faltam dar baixa. None se não há o que dizer."""
    do = sorted((a for a in aps if a['data_evento'] == str(ontem)), key=lambda a: ((a.get('evento') or '').lower(), (a.get('entrada') or '').lower(), a['id']))
    velhas = sorted((a for a in aps if a['data_evento'] < str(ontem) and a['status'] == 'PENDING'), key=lambda a: (a['data_evento'], a['id']))
    if not do and not velhas:
        return None
    mapa = esportes()
    t = {'u': 0.0, 'BRL': 0.0, 'USD': 0.0, 'lu': 0.0, 'lBRL': 0.0, 'lUSD': 0.0, 'ru': 0.0, 'rBRL': 0.0, 'rUSD': 0.0}
    baixa, falta, cont = 0, 0, {'WON': 0, 'LOST': 0, 'VOID': 0}
    revisar, na_mao, esperando = [], [], []
    for a in do:
        m = 'USD' if a.get('moeda') == 'USD' else 'BRL'
        t['u'] += fl(a.get('stake_unidades'))
        t[m] += fl(a.get('stake_usd')) if m == 'USD' else fl(a.get('stake_reais'))
        l = linhas.get(a['id']) or {}
        st = l.get('status_proposto')
        nome = nome_aposta(a)
        if a['status'] != 'PENDING':                    # marcada diferente do robô: vai pra lista das marcadas diferente do placar
            baixa += 1
            t['lu'] += fl(a.get('lucro_unidades'))
            t['l' + m] += fl(a.get('lucro_usd')) if m == 'USD' else fl(a.get('lucro_reais'))
            continue
        falta += 1
        tipo, txt = situacao(l, brt)
        if st:
            pu, pd = previsto(a, st)
            t['ru'] += pu or 0.0
            t['r' + m] += pd or 0.0
            cont['WON' if 'WON' in st else 'LOST' if 'LOST' in st else 'VOID'] += 1
        if tipo == 'revisar':
            revisar.append(f'• {nome} · {txt}')
        elif tipo == 'mao':
            esporte = mapa.get(a.get('esporte_id')) or 'sem esporte'
            na_mao.append((esporte.lower(), f'• {esporte} · {nome}' + (f' · {txt}' if txt else '')))
        elif tipo == 'espera':
            esperando.append(f'• {nome} · {txt}')
    na_mao = [x for _, x in sorted(na_mao, key=lambda x: x[0])]
    apur = sum(cont.values())
    p = [f"☀️ Fechamento de ontem · {SEMANA[ontem.weekday()]} {ontem.strftime('%d/%m')}", '']
    if do:
        marcado = f" · {uni(t['lu'], True)} · {din(t['lBRL'], 'BRL', True)} · {din(t['lUSD'], 'USD', True)}" if baixa else ''
        p.append(f"🎯 {len(do)} {'entrada' if len(do) == 1 else 'entradas'} · {uni(t['u'])} · {din(t['BRL'], 'BRL')} · {din(t['USD'], 'USD')}")
        p += [f'✅ Com baixa: {baixa}{marcado}', f'⏳ Faltam dar baixa: {falta}'] if falta else [f'✅ Todas com baixa{marcado}']
        if apur:
            p += ['', (f"🤖 Das {falta} que faltam, o robô já apurou {apur}" if falta > 1 else '🤖 O robô já apurou a que falta')
                  + f": 🟢 {cont['WON']} · 🔴 {cont['LOST']}" + (f" · ⚪ {cont['VOID']}" if cont['VOID'] else ''),
                  f"📊 Resultado do dia até aqui (baixas + robô): {uni(t['lu'] + t['ru'], True)} · {din(t['lBRL'] + t['rBRL'], 'BRL', True)} · "
                  f"{din(t['lUSD'] + t['rUSD'], 'USD', True)}"]
    else:
        p.append('Ontem não teve entrada.')
    antigas = []
    for a in velhas:
        tipo, txt = situacao(linhas.get(a['id']) or {}, brt)
        antigas.append(f"• {a['data_evento'][8:10]}/{a['data_evento'][5:7]} · {nome_aposta(a)} · {txt or 'sem apuração automática'}")
    return '\n'.join(junta_secoes(p, ((f'⚠️ Pra revisar ({len(revisar)})', revisar),
                                      (f'✋ Sem apuração automática, baixa na mão ({len(na_mao)})', na_mao),
                                      (f'🕒 Ainda sem resultado ({len(esperando)})', esperando),
                                      (f'📌 De dias anteriores, ainda sem baixa ({len(antigas)})', antigas))))

NOME_MARCA = dict(NOME_ST, PENDING='pendente')
SOMBRA_DESDE = datetime(2026, 11, 12, tzinfo=timezone.utc)      # o robô propõe desde 12/11
DIV = {'quando': None, 'lista': None}                           # a lista aberta, relida a cada 5 min

def prova_curta(motivo):
    """A conta do robô sem o código do status: 'Sandefjord 5x5 Molde [FULL_TIME 2026-11-08] reg 5-5' -> 'Sandefjord 5x5 Molde'."""
    s = re.sub(r'\s*\[[^\]]*\]', '', motivo or '')
    s = re.sub(r'(\d+)x(\d+)(.*?) reg \1-\2\b', r'\1x\2\3', s)
    s = s.replace(' || ', ' / ').replace('=', ' ')
    return curto(re.sub(r'\s+', ' ', s).strip(), 110)

def divergencias():
    """As apostas marcadas diferente do placar que seguem abertas: [(linha de apuracao_divergencias, aposta)], pelo número.
    Acrescenta as que a sombra achou e tira as que passaram a bater. Só grava em modo ligado; em ensaio fica na memória."""
    agora = agora_utc()
    if DIV['lista'] is not None and agora - DIV['quando'] < timedelta(minutes=5):
        return DIV['lista']
    vivo = tg_vivo()
    campos = 'apuracao_divergencias?select=n,aposta_id,placar,prova,ressalva,situacao&order=n.asc'
    tab = sb_get(campos)
    tem = {t['aposta_id'] for t in tab}
    desde = max(SOMBRA_DESDE, agora - timedelta(days=45))
    props = sb_todos(f'apuracoes?select=aposta_id,status_proposto,motivo&status_proposto=not.is.null&proposto_em=gte.{iso(desde)}&order=aposta_id.asc')
    props = [p for p in props if p['aposta_id'] not in tem and p['aposta_id'] not in PULAR]
    marca = {}
    ids = [p['aposta_id'] for p in props]
    for i in range(0, len(ids), 100):
        for a in sb_get('apostas?select=id,status&id=in.(' + ','.join(ids[i:i + 100]) + ')'):
            marca[a['id']] = a['status']
    novas = []
    for p in props:
        st = marca.get(p['aposta_id'])
        if st in (None, 'PENDING', 'CASH OUT') or st == p['status_proposto']:
            continue
        prova, _, ress = (p.get('motivo') or '').partition(' | ressalva: ')
        novas.append({'aposta_id': p['aposta_id'], 'placar': p['status_proposto'], 'prova': prova_curta(prova) or 'conta do robô',
                      'ressalva': ress.strip() or None, 'origem': 'sombra'})
    if novas and vivo:
        r = requests.post(f'{SB_URL}/rest/v1/apuracao_divergencias', headers=_cab({'Prefer': 'resolution=ignore-duplicates,return=minimal'}),
                          data=json.dumps(novas, ensure_ascii=False).encode('utf-8'), timeout=30)
        r.raise_for_status()
        log('marcadas diferente do placar, novas da sombra:', len(novas))
        tab = sb_get(campos)
    elif novas:
        tab = tab + [dict(x, n=None, situacao='aberta') for x in novas]
    abertas = [t for t in tab if t.get('situacao') == 'aberta']
    aps = {}
    ids = [t['aposta_id'] for t in abertas]
    for i in range(0, len(ids), 100):
        for a in sb_get('apostas?select=id,data_evento,evento,entrada,tipo_aposta,status,odd,moeda,stake_reais,stake_usd,bookie_id,esporte_id&id=in.('
                        + ','.join(ids[i:i + 100]) + ')'):
            aps[a['id']] = a
    lista = []
    for t in abertas:
        a = aps.get(t['aposta_id'])
        if not a:
            continue
        if a['status'] in (t['placar'], 'CASH OUT'):                 # a marcação passou a bater com o placar: sai da lista
            if vivo and t.get('n'):
                r = requests.patch(f"{SB_URL}/rest/v1/apuracao_divergencias?aposta_id=eq.{t['aposta_id']}", headers=_cab({'Prefer': 'return=minimal'}),
                                   data=json.dumps({'situacao': 'corrigida', 'resolvida_em': iso(agora)}).encode('utf-8'), timeout=30)
                r.raise_for_status()
                log(f"marcada diferente do placar #{t['n']}: a marcação passou a bater, saiu da lista")
            continue
        lista.append((t, a))
    DIV['lista'], DIV['quando'] = lista, agora
    return lista

ICONE_ESPORTE = {'futebol': '⚽', 'futebol feminino': '⚽', 'nba': '🏀', 'wnba': '🏀', 'basquete': '🏀', 'nhl': '🏒', 'hockey no gelo': '🏒',
                 'nfl': '🏈', 'futebol americano': '🏈', 'mma': '🥊', 'ufc': '🥊', 'boxe': '🥊', 'tênis': '🎾', 'vôlei': '🏐', 'handebol': '🤾',
                 'counter-strike': '🎮', 'league of legends': '🎮', 'dota 2': '🎮', 'valorant': '🎮', 'rainbow six': '🎮', 'crossfire': '🎮',
                 'mlb': '⚾', 'beisebol': '⚾', 'rugby': '🏉', 'fórmula 1': '🏎️', 'fórmula 2': '🏎️'}

def icone_esporte(a):
    return ICONE_ESPORTE.get((esportes().get(a.get('esporte_id')) or '').strip().lower(), '🏟️')

def texto_divergencias(lista):
    """Um bloco por aposta, separado por linha em branco: o jogo, a entrada, e a marcação contra o placar. None se não tem nenhuma aberta."""
    if not lista:
        return None
    fim = ['', '✏️ Sai da lista quando a marcação no dashboard bater com o placar.',
           '💬 Se a casa pagou do jeito que está marcado, manda o número (#) no chat do Claude.']
    p, postas = [f'❗ Marcadas diferente do placar: {len(lista)}'], 0
    for t, a in lista:
        d = a.get('data_evento') or ''
        odd = f" @{fl(a.get('odd')):.2f}".replace('.', ',') if a.get('odd') else ''
        ress = (t.get('ressalva') or '').strip()
        bloco = ['', f"#{t.get('n') or '?'} · {d[8:10]}/{d[5:7]} · {icone_esporte(a)} {curto(a.get('evento'), 44) or 'sem evento'}",
                 '🎯 ' + ' · '.join(x for x in (enxuta(a.get('entrada') or a.get('evento'), 60) + odd, stake_txt(a), casa_de(a)) if x),
                 f"{BOLA.get(a['status'], '⏳')} Marcada {NOME_MARCA.get(a['status'], a['status'])} ➜ "
                 f"{BOLA.get(t['placar'], '')} pelo placar ({t['prova']}) é {NOME_ST.get(t['placar'], t['placar'])}"]
        if ress:
            bloco.append(f'💡 {ress[:1].upper()}{ress[1:]}')
        if sum(len(x) + 1 for x in p + bloco + fim) + 20 > TETO_MSG:
            break
        p += bloco
        postas += 1
    if postas < len(lista):
        p += ['', f'… e mais {len(lista) - postas}']
    return '\n'.join(p + fim)

def deste_jogo(a, l, jid):
    """Da múltipla de jogadores em jogos diferentes, só o que é deste jogo e, no fim, quem está nos outros:
    'Adem Bona Acima 9.5 Pontos, Acima 9.5 Rebotes (+ Luke Kornet)'. None se ela é de um jogo só ou se o texto não separa os jogadores."""
    pernas = ((l or {}).get('ficha') or {}).get('pernas') or []
    aqui = {g.get('k') for g in ((l or {}).get('jogos') or []) if isinstance(g, dict) and str(g.get('id')) == str(jid)}
    if not aqui or len(aqui) >= len(pernas) or not all(isinstance(p, dict) and p.get('tipo') == 'jogador' and p.get('jog') for p in pernas):
        return None
    daqui = list(dict.fromkeys(p['jog'] for k, p in enumerate(pernas) if k in aqui))
    outros = [n for n in dict.fromkeys(p['jog'] for k, p in enumerate(pernas) if k not in aqui) if n not in daqui]
    partes, dono, vistos = [], None, set()
    for x in re.split(r'\s\+\s', a.get('entrada') or ''):          # cada pedaço é do jogador que ele cita; sem nome, do pedaço de antes
        citados = [n for n in daqui + outros if f' {norm_p(n)} ' in f' {norm_p(x)} ']
        if len(citados) > 1:
            return None
        dono = citados[0] if citados else dono
        vistos.update(citados)
        if dono in daqui:
            partes.append(x.strip())
    if not outros or vistos != set(daqui + outros):
        return None
    return enxuta(' + '.join(partes), 70) + f" (+ {', '.join(outros[:2])}" + (f' e mais {len(outros) - 2}' if len(outros) > 2 else '') + ')'

def rotulo_aposta(a, texto=None):
    tipo = (a.get('tipo_aposta') or '').strip()
    pre = (tipo + ': ') if tipo.lower() in ('dupla', 'tripla', 'multipla', 'múltipla') else ''
    return pre + (texto or enxuta(a.get('entrada') or a.get('evento'), 70)) + (f" @{fl(a.get('odd')):.2f}".replace('.', ',') if a.get('odd') else '')

CASAS = {'quando': 0.0, 'mapa': {}}

def casas():
    """Nome das casas de aposta (tabela bookies), relido a cada hora. Se a leitura falhar, a mensagem sai sem a casa."""
    idade = time.time() - CASAS['quando']
    if idade > 3600 or (not CASAS['mapa'] and idade > 120):
        CASAS['quando'] = time.time()
        try:
            CASAS['mapa'] = {b['id']: b['nome'] for b in sb_get('bookies?select=id,nome') if b.get('nome')}
        except Exception as ex:
            log('aviso: não li as casas de aposta:', type(ex).__name__)
    return CASAS['mapa']

def casa_de(a):
    return casas().get(a.get('bookie_id')) or ''

def stake_txt(a):
    """O valor da entrada na moeda dela: reais ou dólar, nunca somados."""
    usd = a.get('moeda') == 'USD'
    v = fl(a.get('stake_usd')) if usd else fl(a.get('stake_reais'))
    return din(v, 'USD' if usd else 'BRL') if v else ''

def linha_entrada(a, texto=None):
    """A entrada como vai na mensagem do jogo: o que é, a odd, o valor e a casa."""
    return ' · '.join(x for x in (rotulo_aposta(a, texto), stake_txt(a), casa_de(a)) if x)

def hora_brt(d):
    return d.astimezone(BRT).strftime('%H:%M')

# ---- quanto cada jogador já fez: no intervalo, no 4º quarto e no fim (NBA)
PARCIAIS = os.environ.get('AP_PARCIAIS', 'desligado').strip().lower()    # desligado | ensaio (só escreve no log) | ligado
PARCIAL_LOG = {}                                                         # no ensaio: o que já foi pro log de cada jogo
MET_CURTA = {'pontos': 'pts', 'rebotes': 'reb', 'assistencias': 'ast'}

def pernas_de_jogador(l, esp, jid):
    """As pernas desta aposta que são de jogador da NBA e deste jogo, na ordem do texto."""
    fichas, out = (l.get('ficha') or {}).get('pernas') or [], []
    if esp != 'nba':
        return out
    for g in (l.get('jogos') or []):
        if isinstance(g, dict) and str(g.get('id')) == str(jid) and isinstance(g.get('k'), int) and g['k'] < len(fichas):
            p = fichas[g['k']]
            if (isinstance(p, dict) and p.get('tipo') == 'jogador' and p.get('jog') and p.get('met') and num(p.get('linha')) is not None
                    and p.get('lado') in ('over', 'under') and (p.get('per') or 'jogo') == 'jogo'):
                out.append(p)
    return out

def quanto_fez(p, v, acabou=False):
    """Uma estatística contra a linha da aposta: '8/13 pts' (tem 8, precisa de 13), '14/13 pts ✅', '9 pts (até 12)', '13 pts (até 12) ❌'.
    Com o jogo acabado, cada uma sai com ✅ ou ❌."""
    linha, nome = num(p['linha']), '+'.join(MET_CURTA.get(x.strip(), x.strip()) for x in str(p['met']).split('+'))
    if v == linha and (acabou or p['lado'] == 'under'):
        return f'{v:g} {nome} (na linha)'            # linha inteira: parar nela devolve
    if p['lado'] == 'over':
        return f'{v:g}/{math.floor(linha) + 1} {nome}' + (' ✅' if v > linha else ' ❌' if acabou else '')
    return f'{v:g} {nome} (até {math.ceil(linha) - 1})' + (' ❌' if v > linha else ' ✅' if acabou else '')

def quanto_duplo(p, box, acabou=False):
    """O duplo-duplo do jogador: 'duplo-duplo 1/2 (11 pts, 7 reb, 3 ast)', com quantas estatísticas já têm 10."""
    chave = acha_jogador(p['jog'], box)
    n = quantos_de_dez(next(j['stats'] for j in box if norm_p((j['nomes'] or [''])[0]) == chave))
    precisa = DUPLO[p['met']]
    return f"{p['met'].replace('_', '-')} {min(n, precisa)}/{precisa}" + (' ✅' if n >= precisa else ' ❌' if acabou else '') + f" ({numeros_do_duplo('nba', box, p['jog'])})"

def linha_jogadores(pernas, box, acabou=False):
    """'↳ 8/13 pts · 5/8 reb · 1/3 ast'; com mais de um jogador na aposta, o nome vai na frente dos números dele. Vazio se não deu pra ver nenhum."""
    por_jogador = {}
    for p in pernas:
        try:
            v = stat_na_lista('nba', box, p['jog'], p['met'])
        except NaoSei:
            continue
        txt = (('não jogou' if acabou else 'ainda não jogou') if v == 'VOID' else quanto_duplo(p, box, acabou) if p['met'] in DUPLO
               else quanto_fez(p, v, acabou))
        lista = por_jogador.setdefault(p['jog'], [])
        if txt not in lista:
            lista.append(txt)
    if not por_jogador:
        return ''
    um_so = len({p['jog'] for p in pernas}) == 1
    return '↳ ' + ' · '.join(('' if um_so else nome + ' ') + ' · '.join(lista) for nome, lista in por_jogador.items())

def com_numeros(linhas, box, apostas, esp, jid, acabou=False):
    """As linhas da mensagem do jogo com os números dos jogadores embaixo de cada entrada. Devolve (linhas, tem algum número?)."""
    out, tem = [], False
    for linha, (a, l) in zip(linhas, apostas):
        out.append(linha)
        extra = linha_jogadores(pernas_de_jogador(l, esp, jid), box, acabou) if box else ''
        if extra:
            out.append(extra)
            tem = True
    return out, tem

def box_do_fim(x):
    """Os jogadores do jogo que acabou, do que a apuração já leu. Não pede nada a fonte nenhuma."""
    if x.get('fonte') == 'hl':
        return HL.box_final(x) if HL else []
    v = RESUMOS.get((x['esp'], x['ev_id']))
    return ((v[1] or {}).get('jogadores') or []) if v else []

def onde_txt(onde):
    """'intervalo' -> 'no intervalo'; 'prorrogação' -> 'na prorrogação'."""
    return ('na ' if (onde or '').endswith('prorrogação') else 'no ') + (onde or 'jogo')

def avisos():
    """Uma olhada: painel do dia e uma mensagem por jogo. Lê do banco e do placar; só escreve em apuracao_avisos."""
    if TG_MODO == 'desligado' and not ENSAIANDO[0]:
        return
    av_carrega()
    agora = agora_utc()
    brt = agora.astimezone(BRT)
    dia = (brt - timedelta(hours=5)).date()                 # o "dia" do painel vira às 5h
    d0, d1, d30, d7 = dia - timedelta(days=1), dia + timedelta(days=1), dia - timedelta(days=30), dia + timedelta(days=7)
    # + as pendentes dos próximos dias: múltipla que passou pro dia do jogo seguinte ainda sai na mensagem do jogo que acabou
    aps = sb_todos('apostas?select=id,data_evento,evento,entrada,tipo_aposta,status,odd,moeda,stake_unidades,stake_reais,stake_usd,'
                   'lucro_unidades,lucro_reais,lucro_usd,esporte_id,bookie_id'
                   f'&or=(and(data_evento.gte.{d0},data_evento.lte.{d1}),and(status.eq.PENDING,data_evento.gte.{d30},data_evento.lt.{d0}),'
                   f'and(status.eq.PENDING,data_evento.gt.{d1},data_evento.lte.{d7}))&order=id.asc')
    aps = [a for a in aps if a['id'] not in PULAR and a.get('data_evento')]
    linhas = carrega_linhas([a['id'] for a in aps]) if aps else {}
    acerta_linhas(aps, linhas)
    PLACARES.clear()
    hl_acompanha(aps, linhas)                               # com a segunda fonte, o placar é relido aqui, no passo que a cota aguenta

    # jogos com aposta: chave -> dados
    jogos = {}
    for a in aps:
        l = linhas.get(a['id']) or {}
        for g in (l.get('jogos') or []):
            ini = de_iso(g.get('inicio'))
            if not ini or not (agora - timedelta(hours=8) <= ini <= agora + timedelta(hours=20)):
                continue
            j = jogos.setdefault((g.get('esp'), str(g.get('id'))), {'esp': g.get('esp'), 'id': str(g.get('id')), 'casa': g.get('casa'), 'fora': g.get('fora'),
                                                                   'inicio': ini, 'dia_espn': g.get('dia_espn'), 'apostas': {}})
            j['apostas'][a['id']] = (a, l)

    # situação de agora de cada jogo que já devia ter começado
    for j in jogos.values():
        j['agora'] = None
        if j['inicio'] > agora + timedelta(minutes=3) or j['esp'] not in CAM or (MEM.get(f"jogo:{j['esp']}:{j['id']}") or {}).get('estado') == 'fim':
            continue
        try:
            if j.get('dia_espn'):
                lista = jogos_do_dia(j['esp'], date.fromisoformat(j['dia_espn']))
            else:
                lista = candidatos(j['esp'], j['inicio'].astimezone(BRT).date())
            j['agora'] = next((x for x in lista if x['id'] == j['id']), None)
        except Exception:
            log('ERRO ao ler o placar ao vivo', j['id'], traceback.format_exc()[-200:].replace('\n', ' / '))

    def placar_txt(j):
        x = j['agora']
        if not x:
            return f"{j['casa']} x {j['fora']}"
        t0, t1 = x['times']
        casa, fora = (t0, t1) if t0['casa'] else (t1, t0)
        if casa['placar'] is None or fora['placar'] is None:
            return f"{j['casa']} x {j['fora']}"
        return f"{nome_time(casa)} {casa['placar']}x{fora['placar']} {nome_time(fora)}"

    def pernas_do_jogo(l, jid):
        return [g for g in (l.get('jogos') or []) if isinstance(g, dict) and str(g.get('id')) == str(jid)]

    def perdeu_fora(l, jid):
        """A múltipla perdeu noutro jogo, e não neste: o número do jogador daqui pode ter batido, e mesmo assim ela é red."""
        perdidas = [str(g.get('id')) for g in (l.get('jogos') or []) if isinstance(g, dict) and g.get('st') == 'LOST']
        return bool(perdidas) and str(jid) not in perdidas

    def perna_feita(l, jid):
        """As pernas desta aposta neste jogo já têm resultado: múltipla que segue viva nas outras não precisa esperar a apuração."""
        aqui = pernas_do_jogo(l, jid)
        return bool(aqui) and all(g.get('st') for g in aqui)

    def segue_txt(a, l, j):
        """Múltipla que continua depois deste jogo: qual é a próxima perna e se a aposta já passou pro dia dela."""
        outras = sorted((g for g in (l.get('jogos') or []) if isinstance(g, dict) and str(g.get('id')) != str(j['id']) and not g.get('st')),
                        key=lambda g: g.get('inicio') or '')
        if outras:
            g = outras[0]
            ini = de_iso(g.get('inicio'))
            txt = f"segue {quando_txt(ini, brt) + ' em ' if ini else 'em '}{g.get('casa')} x {g.get('fora')}"
        else:
            faltam = len((l.get('ficha') or {}).get('pernas') or []) - sum(1 for g in (l.get('jogos') or []) if isinstance(g, dict) and g.get('st'))
            txt = 'segue na outra perna' if faltam == 1 else 'segue nas outras pernas'
        dia_jogo = j['inicio'].astimezone(BRT).date()
        if (a.get('data_evento') or '') > str(dia_jogo):
            d = a['data_evento']
            txt += f" · a aposta fica em {d[8:10]}/{d[5:7]}"
        return txt

    def linha_aposta(a, l, com_resultado, j):
        st = a['status'] if a['status'] != 'PENDING' else (l.get('status_proposto') if com_resultado else None)
        entrada = linha_entrada(a, deste_jogo(a, l, j['id']))
        if st in BOLA:
            quem = '' if a['status'] != 'PENDING' else (' (robô)' if l.get('classe') == 'apurou' else ' (robô, confere)')
            onde = ' noutro jogo' if st == 'LOST' and perdeu_fora(l, j['id']) else ''
            return f"{BOLA[st]} {entrada} · {NOME_ST[st]}{onde}{quem}"
        if com_resultado:
            aqui = pernas_do_jogo(l, j['id'])
            n = len((l.get('ficha') or {}).get('pernas') or [])
            feitas = [g for g in (l.get('jogos') or []) if isinstance(g, dict) and g.get('st')]
            if a['status'] == 'PENDING' and aqui and all(g.get('st') in BOLA and g.get('st') != 'LOST' for g in aqui) and n > len(feitas):
                sts = {g['st'] for g in aqui}
                if len(sts) == 1:
                    s = sts.pop()
                    nome = NOME_ST[s] + (' nesta perna' if len(aqui) == 1 else ' nas pernas deste jogo')
                else:
                    s, nome = 'WON', 'sem red nas pernas deste jogo'
                return f"{BOLA[s]} {entrada} · {nome}; {segue_txt(a, l, j)}"
            return f"⚪ {entrada} · sem apuração automática"
        s = l.get('status_proposto')
        if a['status'] == 'PENDING' and s in BOLA:         # múltipla que já se decidiu num jogo anterior: não é mais entrada em jogo
            return f"{BOLA[s]} {entrada} · já {NOME_ST[s]}" + (' (robô)' if l.get('classe') == 'apurou' else ' (robô, confere)')
        return f"🎯 {entrada}"

    def ordem(a, l, j, acabou):
        """A ordem das entradas na mensagem: as do mesmo jogador juntas, a simples antes da múltipla. Com o jogo andando, a que já se
        decidiu vai pro fim; com o jogo acabado, os greens primeiro e os reds por último."""
        st = a['status'] if a['status'] != 'PENDING' else l.get('status_proposto')
        daqui = pernas_do_jogo(l, j['id'])
        quem = next((norm_p(p['jog']) for p in pernas_de_jogador(l, j['esp'], j['id'])), '')
        return (NA_FILA.get(st, 2) if acabou else st in BOLA, quem, len((l.get('ficha') or {}).get('pernas') or []) > len(daqui), a['id'])

    def corpo(j, topo, lista, box, onde='', acabou=False):
        """O texto da mensagem do jogo: o topo e uma linha por entrada. Com os números dos jogadores (AP_PARCIAIS), eles vão embaixo
        de cada entrada; em ensaio, só no log. O que não couber numa mensagem volta pro texto simples."""
        lista = sorted(lista, key=lambda al: ordem(*al, j, acabou))
        linhas_a = [linha_aposta(a, l, acabou, j) for a, l in lista]
        simples = '\n'.join([topo] + linhas_a)
        if PARCIAIS not in ('ensaio', 'ligado') or not box:
            return simples
        cheias, tem = com_numeros(linhas_a, box, lista, j['esp'], j['id'], acabou)
        if not tem:
            return simples
        cheio = '\n'.join([topo] + ([f'📊 Jogadores {onde}'] if onde else []) + cheias)
        if len(cheio) > TETO_MSG:
            return simples
        if PARCIAIS == 'ligado':
            return cheio
        k = f"{j['esp']}:{j['id']}"
        if PARCIAL_LOG.get(k) != (onde, acabou):                   # em ensaio: uma vez por leitura, no log
            PARCIAL_LOG[k] = (onde, acabou)
            log(f'PARCIAL (só no log) [{k}]:\n{cheio}')
        return simples

    def parcial_txt(x):
        """Os números dos jogadores de agora: (lista, 'no intervalo (22:58)') ou ([], '')."""
        p = HL.parcial(x) if PARCIAIS in ('ensaio', 'ligado') and hl_ativa() and x.get('fonte') == 'hl' else None
        return (p['box'], f"{onde_txt(p['onde'])} ({hora_brt(p['quando'])})") if p else ([], '')

    # uma mensagem por jogo
    # placar fora: o jogo que já começou vai pro painel, sem placar. Com a segunda fonte, só conta o esporte em que ela também parou
    fora = None if hl_ativa() else fonte_fora()
    parados = {e: HL.fora(e) for e in highlightly.HOST if HL.fora(e)} if hl_ativa() and fonte_fora() else {}
    vivos, seguir, sem_placar = [], [], []
    for chave_j, j in sorted(jogos.items(), key=lambda x: x[1]['inicio']):
        chave = f"jogo:{j['esp']}:{j['id']}"
        e = MEM.get(chave) or {}
        x = j['agora']
        lista = list(j['apostas'].values())
        ic = ICONE.get(j['esp'], '•')
        if x is None or x.get('estado') == 'pre':
            if j['inicio'] > agora:
                seguir.append(j)
            elif (fora or parados) and x is None and e.get('estado') != 'fim' and agora - j['inicio'] < timedelta(minutes=DUR.get(j['esp'], 120) + 60):
                sem_placar.append(j)
            continue
        if x.get('estado') == 'in' or (not x['completo'] and x.get('estado') != 'post'):
            vivos.append(j)
            box, onde = parcial_txt(x)
            txt = corpo(j, f"{placar_txt(j)} · {x.get('detalhe') or 'ao vivo'}", lista, box, onde)
            if e.get('estado') in (None, 'pre'):                      # o jogo começou: a partida e em que entrada estamos; toca fora do silêncio
                comeco = 'Começou · ' if agora - j['inicio'] < timedelta(minutes=15) else 'Ao vivo · '     # pegou o jogo andando
                av_manda(chave, f'{ic} {comeco}{txt}', 'vivo', novo=not e.get('msg_id'), avisa=True)
            elif e.get('estado') == 'vivo':
                av_manda(chave, f'{ic} {txt}', 'vivo')
            continue
        if x['completo'] and e.get('estado') != 'fim':
            if agora - j['inicio'] > timedelta(hours=6) and e.get('estado') is None:
                MEM[chave] = {'msg_id': None, 'texto': None, 'estado': 'fim', 'quando': agora}      # jogo antigo: não anuncia
                continue
            abertas = [a for a, l in lista if a['status'] == 'PENDING' and not l.get('final') and not perna_feita(l, j['id'])]
            desde = e.get('fim_visto') or agora
            e2 = MEM.setdefault(chave, {'msg_id': None, 'texto': None, 'estado': e.get('estado'), 'quando': agora})
            e2['fim_visto'] = desde
            if abertas and agora - desde < timedelta(minutes=12):
                URGENTE.update(a['id'] for a in abertas)                   # pede a apuração já e espera a próxima olhada
                if e.get('estado') == 'vivo':
                    box, onde = parcial_txt(x)                             # os últimos que leu, até sair o resultado
                    av_manda(chave, corpo(j, f"{ic} {placar_txt(j)} · fim de jogo", lista, box, onde), 'vivo')
                continue
            box = box_do_fim(x) if PARCIAIS in ('ensaio', 'ligado') else []
            fim = corpo(j, f"🏁 Fim · {placar_txt(j)}", lista, box, acabou=True)
            if e.get('msg_id') and e['msg_id'] > 0:
                av_manda(chave, corpo(j, f"{ic} {placar_txt(j)} · fim de jogo", lista, box, acabou=True), 'vivo')
            if av_manda(chave + ':fim', fim, 'fim', novo=True, avisa=True, responde=(MEM.get(chave) or {}).get('msg_id')):
                MEM.setdefault(chave, {})['estado'] = 'fim'
                av_guarda(chave, estado='fim')

    # painel do dia
    do_dia = [a for a in aps if a['data_evento'] == str(dia)]
    if do_dia or MEM.get(f'painel:{dia}'):
        tot = {'n': 0, 'u': 0.0, 'BRL': 0.0, 'USD': 0.0, 'pn': 0, 'pu': 0.0, 'pBRL': 0.0, 'pUSD': 0.0, 'lu': 0.0, 'lBRL': 0.0, 'lUSD': 0.0,
               'ru': 0.0, 'rBRL': 0.0, 'rUSD': 0.0, 'rn': 0, 'conf': 0}
        for a in do_dia:
            m = 'USD' if a.get('moeda') == 'USD' else 'BRL'
            d = fl(a.get('stake_usd')) if m == 'USD' else fl(a.get('stake_reais'))
            tot['n'] += 1
            tot['u'] += fl(a.get('stake_unidades'))
            tot[m] += d
            l = linhas.get(a['id']) or {}
            if a['status'] == 'PENDING':
                tot['pn'] += 1
                tot['pu'] += fl(a.get('stake_unidades'))
                tot['p' + m] += d
                if l.get('status_proposto'):
                    pu, pd = previsto(a, l['status_proposto'])
                    if pu is not None:
                        tot['rn'] += 1
                        tot['ru'] += pu
                        tot['r' + m] += pd
                    if l.get('classe') == 'conferir':
                        tot['conf'] += 1
            else:
                tot['lu'] += fl(a.get('lucro_unidades'))
                tot['l' + m] += fl(a.get('lucro_usd')) if m == 'USD' else fl(a.get('lucro_reais'))
        p = [f"📅 Hoje · {SEMANA[dia.weekday()]} {dia.strftime('%d/%m')} · {brt.strftime('%H:%M')}",
             '',
             f"🎯 Entradas {tot['n']} · investido {uni(tot['u'])}",
             f"💰 {din(tot['BRL'], 'BRL')} · {din(tot['USD'], 'USD')}",
             f"⏳ Pendentes {tot['pn']} · {uni(tot['pu'])} · {din(tot['pBRL'], 'BRL')} · {din(tot['pUSD'], 'USD')}",
             f"✅ Resultado marcado {uni(tot['lu'], True)} · {din(tot['lBRL'], 'BRL', True)} · {din(tot['lUSD'], 'USD', True)}"]
        if tot['rn']:
            p += ['', f"🤖 Com o que o robô já apurou ({tot['rn']}): {uni(tot['lu'] + tot['ru'], True)} · {din(tot['lBRL'] + tot['rBRL'], 'BRL', True)} · "
                      f"{din(tot['lUSD'] + tot['rUSD'], 'USD', True)}"]
            if tot['conf']:
                p.append(f"⚠️ {tot['conf']} pra conferir")
        if fora:
            p += ['', f"⚠️ Placar ao vivo parado desde {hora_brt(fora)}: a ESPN não está respondendo ao robô. "
                      "Os avisos dos jogos voltam sozinhos quando ela responder."]
        for esp, desde in parados.items():
            p += ['', f"⚠️ Placar {'do futebol' if esp == 'futebol' else 'da NBA'} parado desde {hora_brt(desde)}: {HL.recado(esp)}."]
        if sem_placar:
            p.append('▶️ Já começaram (sem placar)')
            for j in sem_placar[:12]:
                p.append(f"{ICONE.get(j['esp'], '•')} {hora_brt(j['inicio'])} {j['casa']} x {j['fora']} · {len(j['apostas'])} "
                         + ('entrada' if len(j['apostas']) == 1 else 'entradas'))
            if len(sem_placar) > 12:
                p.append(f'e mais {len(sem_placar) - 12}')
        if vivos:
            p += ['', '▶️ Ao vivo']
            for j in vivos[:12]:
                p.append(f"{ICONE.get(j['esp'], '•')} {placar_txt(j)} · {(j['agora'] or {}).get('detalhe') or ''} · {len(j['apostas'])} "
                         + ('entrada' if len(j['apostas']) == 1 else 'entradas'))
        if seguir:
            p += ['', '🕒 A seguir']
            for j in seguir[:10]:
                quando = j['inicio'].astimezone(BRT)
                outro_dia = '' if quando.date() == brt.date() else SEMANA[quando.weekday()] + ' '
                p.append(f"{ICONE.get(j['esp'], '•')} {outro_dia}{hora_brt(j['inicio'])} {j['casa']} x {j['fora']} · {len(j['apostas'])} "
                         + ('entrada' if len(j['apostas']) == 1 else 'entradas'))
            if len(seguir) > 10:
                p.append(f'e mais {len(seguir) - 10}')
        texto = '\n'.join(p)
        chave = f'painel:{dia}'
        e = MEM.get(chave) or {}
        sem_hora = lambda s: '\n'.join((s or '').split('\n')[1:])
        if not e.get('msg_id'):
            av_manda(chave, texto, 'painel', novo=True)
        elif sem_hora(e.get('texto')) != sem_hora(texto):            # só edita quando muda algo além da hora
            av_manda(chave, texto, 'painel')
        e = MEM.get(chave) or {}
        if tg_vivo() and e.get('msg_id') and e['msg_id'] > 0 and not e.get('fixado') and time.time() - (e.get('tentou_fixar') or 0) > 1800:
            e['tentou_fixar'] = time.time()                           # tenta fixar; se o bot não tem permissão, tenta de novo em meia hora
            try:
                tg('pinChatMessage', chat_id=TG_CHAT, message_id=e['msg_id'], disable_notification=True)
                av_guarda(chave, fixado=True)
                velho = MEM.get(f'painel:{dia - timedelta(days=1)}') or {}
                if velho.get('msg_id') and velho['msg_id'] > 0:       # o painel de ontem sai do alto do grupo
                    try:
                        tg('unpinChatMessage', chat_id=TG_CHAT, message_id=velho['msg_id'])
                    except Exception as ex:
                        log('aviso: não consegui desafixar o painel de ontem:', str(ex)[:160])
            except Exception as ex:
                log('aviso: não consegui fixar o painel:', str(ex)[:160])

    # fechamento de ontem: sai às 7h, com som, e vai sendo corrigido no lugar conforme as baixas entram (AP_FECHAMENTO=desligado: não sai)
    if FECHAMENTO and not ENSAIANDO[0] and brt.hour >= 7:
        ontem = brt.date() - timedelta(days=1)
        chave = f'fechamento:{ontem}'
        e = MEM.get(chave) or {}
        if e.get('msg_id') or brt.hour < 12:                          # um fechamento que não saiu até o meio-dia não sai mais
            txt = texto_fechamento(ontem, brt, aps, linhas)
            if txt and not e.get('msg_id'):
                av_manda(chave, txt, 'fechamento', novo=True, avisa=True)
            elif txt:
                av_manda(chave, txt, 'fechamento')

    # marcadas diferente do placar: uma vez por dia, logo depois do fechamento e sem som; corrigida no lugar quando alguma sai da lista
    # (AP_DIVERGENCIAS=desligado: não sai, e a tabela apuracao_divergencias para de ser mantida; religada, ela se põe em dia
    # com as propostas dos últimos 45 dias)
    if DIVERGENCIAS and not ENSAIANDO[0] and brt.hour >= 7:
        chave = f'divergencias:{brt.date()}'
        e = MEM.get(chave) or {}
        if e.get('msg_id') or brt.hour < 12:
            try:
                txt = texto_divergencias(divergencias())
            except Exception:
                txt = False
                log('ERRO na lista das marcadas diferente do placar:', traceback.format_exc()[-400:].replace('\n', ' / '))
            if txt and not e.get('msg_id'):
                av_manda(chave, txt, 'divergencias', novo=True)
            elif txt:
                av_manda(chave, txt, 'divergencias')
            elif txt is None and e.get('msg_id'):
                av_manda(chave, '✅ Marcadas diferente do placar: nenhuma. Todas batem.', 'divergencias')



# ------------------------------------------------------------------ ensaio da segunda fonte de placar
MEMORIA_ENSAIO = {'mem': {}, 'urgente': set(), 'perguntei': set(), 'adiante': set()}

@contextlib.contextmanager
def ensaio_hl():
    """O robô inteiro com a Highlightly, à parte do de verdade: tem a memória dele, não grava no banco e não manda nada no grupo."""
    pares = (('mem', MEM), ('urgente', URGENTE), ('perguntei', JA_PERGUNTEI), ('adiante', JA_ADIANTE))
    de_verdade = {k: copy.copy(v) for k, v in pares}
    for k, v in pares:
        v.clear()
        v.update(MEMORIA_ENSAIO[k])
    ENSAIANDO[0] = True
    try:
        yield
    finally:
        ENSAIANDO[0] = False
        for k, v in pares:
            MEMORIA_ENSAIO[k] = copy.copy(v)
            v.clear()
            v.update(de_verdade[k])
        PLACARES.clear()

AMOSTRAS = {}

def amostra_hl(nome, dados):
    """Um exemplo de cada resposta da fonte no log, pra conferir o formato (o jogo ao vivo e o acabado também)."""
    e = highlightly.um(dados)
    lista = highlightly.varios(dados)
    achados = [(nome, e)] + [(f"{nome} · {str((x.get('state') or {}).get('description'))}", x) for x in lista if isinstance(x.get('state'), dict)]
    for rotulo, x in achados:
        if x and rotulo not in AMOSTRAS and len(AMOSTRAS) < 40:
            AMOSTRAS[rotulo] = True
            log(f'amostra [{rotulo}]', json.dumps(x, ensure_ascii=False)[:2600])

def main():
    log(f'apurador EM SOMBRA (só propõe; não marca resultado) | múltipla que segue viva muda de dia: {"sim" if MULTIPLA_DATA else "não"} | '
        f'modelo {MODELO} | ciclo {CICLO}s | janela -{ATRAS}/+{FRENTE} dias | '
        f"telegram {TG_MODO}" + (f' (manda de verdade a partir de {iso(TG_DESDE)})' if TG_MODO == 'ensaio' and TG_DESDE else '')
        + f' | fechamento das 7h: {"ligado" if FECHAMENTO else "desligado"}'
        + f' | marcadas diferente do placar: {"ligado" if DIVERGENCIAS else "desligado"}'
        + f' | segunda fonte de placar (Highlightly): {HL_MODO if HL else "desligada" if HL_MODO == "desligado" else "sem chave"}'
        + f' | números dos jogadores: {PARCIAIS}')
    if not SB_KEY or not os.environ.get('ANTHROPIC_KEY'):
        log('ERRO: falta SUPABASE_KEY ou ANTHROPIC_KEY nas variáveis do serviço')
        time.sleep(600)
        sys.exit(1)
    if TG_MODO != 'desligado' and not (TG_TOKEN and TG_CHAT):
        log('aviso: telegram sem TELEGRAM_TOKEN ou TELEGRAM_CHAT; fica só no log')
    cli = cliente()
    prox_ciclo = prox_avisos = ensaio_ciclo = ensaio_avisos = 0.0
    if HL:
        HL.amostra = amostra_hl
    while True:
        if time.time() >= prox_ciclo or URGENTE:
            try:
                ciclo(cli)
            except Exception:
                log('ERRO no ciclo:', traceback.format_exc()[-1500:].replace('\n', ' / '))
            prox_ciclo = time.time() + CICLO
        if TG_MODO != 'desligado' and time.time() >= prox_avisos:
            try:
                avisos()
            except Exception:
                log('ERRO nos avisos:', traceback.format_exc()[-1200:].replace('\n', ' / '))
            prox_avisos = time.time() + AVISOS
        if HL and HL_MODO == 'ensaio':
            with ensaio_hl():
                try:
                    if time.time() >= ensaio_ciclo or URGENTE:
                        ensaio_ciclo = time.time() + CICLO
                        ciclo(cli)
                    if time.time() >= ensaio_avisos:
                        ensaio_avisos = time.time() + AVISOS
                        avisos()
                except Exception:
                    log('ERRO:', traceback.format_exc()[-1500:].replace('\n', ' / '))
        time.sleep(15)


if __name__ == '__main__':
    main()
