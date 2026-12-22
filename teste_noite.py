"""Teste local: a noite do jogo e a aposta que só traz o nome do jogador (21/12/2026). Sem rede; jogos, jogadores e apostas inventados.

1) o dia da aposta: nos esportes americanos, o jogo da 0h30 é da noite anterior, e a aposta feita à tarde não casa com o jogo da
   madrugada que já acabou (em novembro, cinco duplas saíram com os números da noite errada);
2) a perna que só diz o jogador acha o jogo dele pelas outras apostas da noite, e não chuta quando elas não concordam;
3) o texto da dupla em cada mensagem: só o que é daquele jogo, com o nome de quem está no outro;
4) o jogo que acabou agora: a aposta é olhada de novo em minutos, que é quanto a fonte leva pra fechar os números.
O robô inteiro com essas duplas, do intervalo ao fim da noite, está no 6 do teste_highlightly.py.
"""
import os, sys
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apurador as m

falhas = []
def confere(nome, obtido, esperado):
    ok = obtido == esperado
    if not ok:
        falhas.append(nome)
    print(('ok  ' if ok else 'FALHA ') + nome + ('' if ok else f'\n   obtido   = {obtido!r}\n   esperado = {esperado!r}'))

BRT = timezone(timedelta(hours=-3))
def em(dia, hora, minuto=0, mes=11):
    """Um instante, pela hora de Brasília."""
    return datetime(2026, mes, dia, hora, minuto, tzinfo=BRT).astimezone(timezone.utc)

def time_(nome, casa):
    return {'id': nome, 'casa': casa, 'nomes': [nome], 'vn': sorted({m.norm(nome), m.norm(nome.split()[-1])}), 'abrev': None, 'placar': 100 if casa else 90, 'linhas': [], 'venceu': None}
def jogo(i, casa, fora, inicio, esp='nba', acabou=False, liga=''):
    return {'id': i, 'esp': esp, 'ev_id': i, 'times': [time_(casa, True), time_(fora, False)], 'utc': inicio, 'dia_brt': inicio.astimezone(BRT).date(),
            'dia_espn': (inicio - timedelta(hours=5)).date(), 'completo': acabou, 'estado': 'post' if acabou else 'pre',
            'status': 'STATUS_FINAL' if acabou else 'STATUS_SCHEDULED', 'liga': liga, 'detalhes': [], 'detalhe': ''}
JOGOS, JOGARAM = [], {}
m.candidatos = lambda esp, D: [j for j in JOGOS if j['esp'] == esp and abs((j['dia_brt'] - D).days) <= 1]
m.jogos_do_dia = lambda esp, d: [j for j in JOGOS if j['esp'] == esp and j['dia_espn'] == d]
m.tem_fonte = lambda esp, d, vizinho=False: True
LIDOS = []
def resumo_falso(j, jogadores=False):
    LIDOS.append(j['id'])
    return {'jogadores': [{'nomes': [n], 'fora': False, 'stats': {}} for n in JOGARAM.get(j['id'], [])]}
m.resumo = resumo_falso
D = lambda dia, mes=11: date(2026, mes, dia)

# ---------- 1) o dia da aposta
madruga = jogo('madruga', 'Boston Celtics', 'Miami Heat', em(21, 0, 30), acabou=True)        # 0h30 do dia 21: a noite do dia 20
noite21 = jogo('noite21', 'Boston Celtics', 'Utah Jazz', em(21, 21))                          # 21h do dia 21
confere('a noite do jogo: o da 0h30 é da noite anterior; o das 21h, do próprio dia; no futebol, o dia daqui', [
    m.noite_de(madruga), m.noite_de(noite21), m.noite_de(jogo('f', 'A', 'B', em(21, 0, 30), 'futebol'))], [D(20), D(21), D(21)])
confere('jogo da noite da aposta: é o dela, mesmo planilhada na manhã seguinte', [m.prioridade(madruga, D(20)), m.prioridade(madruga, D(20), em(21, 10))], [0, 0])
confere('aposta do dia 21 e o jogo da 0h30 do dia 21: feita antes de ele acabar, ainda pode ser; feita à tarde, não', [
    m.prioridade(madruga, D(21)), m.prioridade(madruga, D(21), em(20, 23)), m.prioridade(madruga, D(21), em(21, 5, 59)), m.prioridade(madruga, D(21), em(21, 6)), m.prioridade(madruga, D(21), em(21, 14))],
    [1, 1, 1, 3, 3])
confere('o vizinho segue vizinho', [m.prioridade(noite21, D(22)), m.prioridade(noite21, D(20), em(20, 14))], [2, 2])
fut = jogo('fut', 'Time Um', 'Time Dois', em(21, 0, 30), 'futebol', acabou=True)
confere('no futebol nada muda: o dia daqui primeiro, o da ESPN depois, feita quando for', [m.prioridade(fut, D(21), em(21, 14)), m.prioridade(fut, D(20), em(21, 14)), m.prioridade(fut, D(22), em(22, 14))], [0, 1, 2])

JOGOS[:] = [madruga, noite21]
um = {'esp': 'nba', 'a': 'Celtics', 'tipo': 'vencedor', 'lado': 'a'}
acha = lambda p, d, criada=None: (lambda r: r[0]['id'] if r[0] else r[2])(m.acha_jogo(p, d, False, criada))
confere('um time só, dois jogos dele: cada aposta com o da noite dela', [acha(um, D(20), em(20, 15)), acha(um, D(20), em(21, 9)), acha(um, D(21), em(21, 14))], ['madruga', 'madruga', 'noite21'])
JOGOS[:] = [madruga]
confere('um time só e o único jogo já tinha acabado quando a aposta foi feita: não é o dela', acha(um, D(21), em(21, 14)), 'sem_jogo')
dois = {'esp': 'nba', 'a': 'Heat', 'b': 'Celtics', 'tipo': 'vencedor', 'lado': 'a'}
confere('os dois times no texto: vale, mesmo planilhada depois do jogo e no dia daqui', acha(dois, D(21), em(21, 14)), 'madruga')
volta = jogo('volta', 'Miami Heat', 'Boston Celtics', em(21, 22))
JOGOS[:] = [madruga, volta]
confere('mas, com outro jogo dos dois naquela noite, é o da noite', acha(dois, D(21), em(21, 14)), 'volta')

# ---------- a perna só com o nome do jogador, pelos jogos que já acabaram (como era)
JOGOS[:] = [madruga, noite21]
JOGARAM.update(madruga=['Pedro Ala', 'Caio Armador'])
so = lambda nome, met='pontos', linha=9.5, lado='over': {'esp': 'nba', 'tipo': 'jogador', 'jog': nome, 'met': met, 'lado': lado, 'linha': linha}
pelo_box = lambda p, d, criada=None: (lambda r: r[0]['id'] if r[0] else r[2])(m.acha_jogo_do_jogador(p, d, criada))
confere('feita à tarde, não pega o jogo da madrugada: espera o da noite', pelo_box(so('Pedro Ala'), D(21), em(21, 14)), 'aguarda')
confere('a da noite do dia 20, sim', pelo_box(so('Pedro Ala'), D(20), em(20, 15)), 'madruga')

# ---------- 2) o jogo do jogador pelas outras apostas
def linha(pernas, *jogos, **k):
    return dict({'ficha': {'pernas': pernas, 'duvida': ''}, 'texto_hash': 'h', 'jogos': [{'k': n, 'id': i, 'ia': 0, 'como': como, 'esp': 'nba', 'dia_espn': str(d)} for n, i, como, d in jogos] or None}, **k)
bucks = jogo('bucks', 'Milwaukee Bucks', 'San Antonio Spurs', em(21, 22))
JOGOS[:] = [madruga, noite21, bucks]
com = lambda nome, a='Celtics', b='Jazz', **k: dict(so(nome), a=a, b=b, **k)
linhas = {'x1': linha([com('Pedro Ala')], (0, 'noite21', 'nome', D(21))),
          'x2': linha([com('Bruno Pivô', 'Spurs', 'Bucks'), com('Pedro Ala')], (0, 'bucks', 'modelo', D(21)), (1, 'noite21', 'nome', D(21))),
          'x3': linha([so('João Ninguém')], (0, 'bucks', 'jogador', D(21))),                       # achado no box, não no texto: não conta
          'velha': linha([com('Pedro Ala', b='Heat')], (0, 'madruga', 'nome', D(20)))}
onde = m.onde_jogam(linhas, {})
confere('onde cada um joga, só pelas apostas que dizem o jogo', {n: sorted(v) for (_, n), v in onde.items()}, {'pedro ala': ['madruga', 'noite21'], 'bruno pivo': ['bucks']})
pelas_outras = lambda nome, d, criada, o=None: (lambda j: j['id'] if j else None)(m.jogo_da_noite(so(nome), d, criada, onde if o is None else o))
confere('cada um no jogo da noite da aposta (o mesmo jogador, dois dias, dois jogos)', [pelas_outras('Pedro Ala', D(21), em(21, 14)), pelas_outras('Pedro Ala', D(20), em(20, 15)), pelas_outras('Bruno Pivô', D(21), em(21, 14))],
        ['noite21', 'madruga', 'bucks'])
confere('o nome quase igual vale (sem o acento, com o Jr.)', [pelas_outras('Bruno Pivo', D(21), em(21, 14)), pelas_outras('Pedro Ala Jr.', D(21), em(21, 14))], ['bucks', 'noite21'])
confere('quem nenhuma outra aposta diz onde joga fica sem jogo', [pelas_outras('João Ninguém', D(21), em(21, 14)), pelas_outras('Pedro', D(21), em(21, 14))], [None, None])
briga = m.onde_jogam(dict(linhas, x4=linha([com('Pedro Ala', 'Spurs', 'Bucks')], (0, 'bucks', 'nome', D(21)))), {})
confere('duas apostas da mesma noite com jogos diferentes: não chuta', pelas_outras('Pedro Ala', D(21), em(21, 14), briga), None)
so_velha = m.onde_jogam({'velha': linhas['velha']}, {})
confere('só a aposta de ontem fala dele, e o jogo já tinha acabado: não é o de hoje', [pelas_outras('Pedro Ala', D(21), em(21, 14), so_velha), pelas_outras('Pedro Ala', D(21), em(20, 23), so_velha)], [None, 'madruga'])

def ap(i, dia, criada, **k):
    return dict({'id': i, 'esporte': 'NBA', 'D': dia, 'data_evento': str(dia), 'criada': criada, 'status': 'PENDING', 'tipo_aposta': 'Dupla', 'evento': 'Dupla', 'entrada': '', 'mercado': ''}, **k)
def casa(vez, tabela):
    m.JA_PERGUNTEI.clear(); m.JA_ADIANTE.clear(); LIDOS.clear()
    c = m.casa_lote(None, vez, tabela)
    return {k: (v[0]['id'], v[2]) if v[0] else v[2] for k, v in c.items()}
m.pergunta = lambda *a, **k: '[]'
dupla = [so('Pedro Ala'), so('Bruno Pivô')]
novas = {'d1': linha(dupla), 's1': linha([com('Pedro Ala')]), 's2': linha([com('Bruno Pivô', 'Spurs', 'Bucks')])}
vez = [ap('d1', D(21), em(21, 14)), ap('s1', D(21), em(21, 14)), ap('s2', D(21), em(21, 14))]
confere('no mesmo ciclo: a dupla vem antes das que dizem o jogo e já sai casada, sem ler jogador nenhum', (casa(vez, novas), LIDOS),
        ({('d1', 0): ('noite21', 'noite'), ('d1', 1): ('bucks', 'noite'), ('s1', 0): ('noite21', 'nome'), ('s2', 0): ('bucks', 'nome')}, []))
confere('sem aposta que diga o jogo: espera a rodada, como era', casa(vez[:1], {'d1': linha(dupla)}), {('d1', 0): 'aguarda', ('d1', 1): 'aguarda'})
JOGOS[:] = [dict(j, completo=j['id'] != 'madruga' or j['completo'], estado='post', status='STATUS_FINAL') for j in JOGOS]
JOGARAM.update(noite21=['Pedro Ala', 'Outro Qualquer'], bucks=['Bruno Pivô'])
confere('a noite acabou: cada um no jogo dele', casa(vez[:1], dict(novas, **{'d1': linha(dupla)}, s1=linhas['x1'], s2=linhas['x2'])), {('d1', 0): ('noite21', 'noite'), ('d1', 1): ('bucks', 'noite')})
JOGARAM.update(noite21=['Outro Qualquer'], bucks=['Bruno Pivô', 'Pedro Ala'])
confere('a outra aposta dizia o jogo errado: acha pelos jogadores, como antes', casa(vez[:1], {'d1': linha(dupla), 's1': linhas['x1'], 's2': linhas['x2']}), {('d1', 0): ('bucks', 'jogador'), ('d1', 1): ('bucks', 'noite')})
JOGARAM.update(noite21=[], bucks=['Bruno Pivô'])
confere('a fonte ainda não fechou os jogadores: fica no jogo que as outras dizem', casa(vez[:1], {'d1': linha(dupla), 's1': linhas['x1'], 's2': linhas['x2']})[('d1', 0)], ('noite21', 'noite'))
JOGOS[:] = [madruga]
m.pergunta = lambda *a, **k: '[{"k": 0, "id": "madruga"}]'
m.casa_pelo_modelo = lambda cli, pend: {c: (madruga, 0) for c, *_ in pend}
apelido = {'esp': 'nba', 'a': 'C’s de Massachusetts', 'tipo': 'vencedor', 'lado': 'a'}
t1 = {'t1': linha([apelido])}
confere('o jogo que o modelo aponta também passa pela noite: um time só e feita à tarde, não', casa([ap('t1', D(21), em(21, 14))], t1), {('t1', 0): 'sem_jogo'})
confere('… na noite certa, sim', casa([ap('t1', D(20), em(20, 15))], t1), {('t1', 0): ('madruga', 'modelo')})

# ---------- 3) o texto da dupla na mensagem de cada jogo
def aposta(entrada, tipo='Dupla'):
    return {'entrada': entrada, 'evento': tipo, 'tipo_aposta': tipo, 'odd': '4.50', 'stake_reais': 0, 'moeda': 'BRL', 'bookie_id': None}
def rotulo(a, l, jid):
    return m.rotulo_aposta(a, m.deste_jogo(a, l, jid))
PA, PR, BP, BR = so('Pedro Ala'), so('Pedro Ala', 'rebotes'), so('Bruno Pivô'), so('Bruno Pivô', 'rebotes')
l4 = linha([PA, PR, BP, BR], (0, 'noite21', 'noite', D(21)), (1, 'noite21', 'noite', D(21)), (2, 'bucks', 'noite', D(21)), (3, 'bucks', 'noite', D(21)))
a4 = aposta('Pedro Ala Acima 9.5 Pontos + Acima 9.5 Rebotes + Bruno Pivô Acima 9.5 Pontos + Acima 9.5 Rebotes')
confere('cada mensagem com o que é dela, e quem está no outro jogo', [rotulo(a4, l4, 'noite21'), rotulo(a4, l4, 'bucks')],
        ['Dupla: Pedro Ala Acima 9.5 Pontos + Acima 9.5 Rebotes (+ Bruno Pivô) @4,50', 'Dupla: Bruno Pivô Acima 9.5 Pontos + Acima 9.5 Rebotes (+ Pedro Ala) @4,50'])
a5 = aposta('Pedro Ala Acima 9.5 Pontos, Acima 9.5 Rebotes + Bruno Pivô 10+ pts / 10+ reb')
confere('com a vírgula e com a barra dentro de cada um', [rotulo(a5, l4, 'noite21'), rotulo(a5, l4, 'bucks')],
        ['Dupla: Pedro Ala Acima 9.5 Pontos, Acima 9.5 Rebotes (+ Bruno Pivô) @4,50', 'Dupla: Bruno Pivô 10+ pts / 10+ reb (+ Pedro Ala) @4,50'])
inteiro = lambda a: m.rotulo_aposta(a)
confere('texto que não separa os jogadores: vai inteiro', [rotulo(aposta('Pedro Ala e Bruno Pivô 10+ pts'), l4, 'noite21'), rotulo(aposta('10+ pts cada um'), l4, 'noite21')],
        [inteiro(aposta('Pedro Ala e Bruno Pivô 10+ pts')), inteiro(aposta('10+ pts cada um'))])
confere('tudo do mesmo jogo, ou o outro que não é de jogador: vai inteiro', [
    m.deste_jogo(a4, linha([PA, BP], (0, 'noite21', 'nome', D(21)), (1, 'noite21', 'nome', D(21))), 'noite21'),
    m.deste_jogo(a4, linha([PA, um], (0, 'noite21', 'nome', D(21)), (1, 'bucks', 'nome', D(21))), 'noite21'),
    m.deste_jogo(a4, {}, 'noite21'), m.deste_jogo(a4, None, 'noite21')], [None, None, None, None])
CT, DV = so('Caio Armador'), so('Davi Lateral')
l6 = linha([PA, BP, CT, DV], (0, 'noite21', 'nome', D(21)), (1, 'bucks', 'noite', D(21)), (2, 'bucks', 'noite', D(21)))      # o 4º ainda sem jogo
a6 = aposta('Pedro Ala 10+ pts + Bruno Pivô 10+ pts + Caio Armador 10+ pts + Davi Lateral 10+ pts', 'Múltipla')
confere('mais de dois nos outros jogos: os dois primeiros e quantos mais', [rotulo(a6, l6, 'noite21'), rotulo(a6, l6, 'bucks')],
        ['Múltipla: Pedro Ala 10+ pts (+ Bruno Pivô, Caio Armador e mais 1) @4,50', 'Múltipla: Bruno Pivô 10+ pts + Caio Armador 10+ pts (+ Pedro Ala, Davi Lateral) @4,50'])
confere('o mesmo jogador em dois jogos não acontece, mas não quebra', m.deste_jogo(a4, linha([PA, PA], (0, 'noite21', 'nome', D(21)), (1, 'bucks', 'nome', D(21))), 'noite21'), None)

# ---------- 4) o jogo que acabou agora: a fonte leva uns minutos pra fechar os números dos jogadores
AG = em(21, 23, 34)
def quando(j, D_=D(21), hoje=D(21), cl='sem_dado'):
    final, prox = m.agenda({'classe': cl, 'status': None, 'jogos': [(0, j, 0, 'nome')]}, {'D': D_}, AG, hoje, 1)
    return final, prox and round((prox - AG).total_seconds() / 60)
fechou = lambda minutos: dict(jogo('f', 'Boston Celtics', 'Utah Jazz', em(21, 21), acabou=True), fim_visto=AG - timedelta(minutes=minutos))
confere('acabou agora e ainda sem os números: olha de novo em 4 min, não em meia hora', [quando(fechou(2)), quando(fechou(25))], [(False, 4), (False, 4)])
confere('acabou faz tempo e segue sem os números, ou veio da ESPN (sem a hora do fim): meia hora', [quando(fechou(40)), quando(jogo('e', 'Boston Celtics', 'Utah Jazz', em(21, 21), acabou=True))], [(False, 30), (False, 30)])
confere('três dias depois, desiste', quando(fechou(2), hoje=D(24)), (True, None))

print('\nFALHAS:', falhas)
sys.exit(1 if falhas else 0)
