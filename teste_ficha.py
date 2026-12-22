"""Teste local do que o robô acerta na leitura da aposta, sem rede e sem modelo: "X+" é X ou mais, e duplo-duplo (e triplo-duplo) é conta do jogador.

Os textos têm o formato das apostas de verdade; os jogos e os números são inventados.
"""
import os, sys, copy
from datetime import date, datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apurador as m

falhas = []
def confere(nome, obtido, esperado):
    ok = obtido == esperado
    if not ok:
        falhas.append(nome)
    print(('ok  ' if ok else 'FALHA ') + nome + ('' if ok else f'\n   obtido   = {obtido!r}\n   esperado = {esperado!r}'))

def j(jog, met, linha, lado='over', **k):
    return dict(dict(esp='nba', a='Knicks', b='Cavs', tipo='jogador', jog=jog, met=met, lado=lado, linha=linha), **k)
OUTRO = {'esp': 'nba', 'a': 'Knicks', 'b': 'Cavs', 'tipo': 'outro'}
def le(entrada, pernas, duvida=''):
    return m.acerta_ficha({'pernas': pernas, 'duvida': duvida}, {'entrada': entrada})

# ---------- 1) "X+" é X ou mais
def linhas(f):
    return [p.get('linha') for p in f['pernas']]
confere('15+, 8+ e 4+ com a linha inteira viram 14,5, 7,5 e 3,5', linhas(le('Fulano 15+ Pontos, 8+ Rebotes, 4+ Assistências', [j('Fulano', 'pontos', 15), j('Fulano', 'rebotes', 8), j('Fulano', 'assistencias', 4)])), [14.5, 7.5, 3.5])
f = {'pernas': [j('Fulano', 'pontos', 14.5)], 'duvida': ''}
confere('a que já veio certa fica igual (o mesmo objeto, pra não gravar à toa)', m.acerta_ficha(f, {'entrada': 'Fulano 15+ Pontos'}) is f, True)
confere('acertar de novo não muda mais nada', (lambda g: m.acerta_ficha(g, {'entrada': 'Fulano 15+ Pontos'}) is g)(le('Fulano 15+ Pontos', [j('Fulano', 'pontos', 15)])), True)
confere('Over 3 de gols segue 3: na linha, devolve', linhas(le('Lyon x Lille Over 3.5 + Roma x Lazio Over 3', [dict(esp='futebol', tipo='total', met='gols', lado='over', linha=3.5), dict(esp='futebol', tipo='total', met='gols', lado='over', linha=3)])), [3.5, 3])
confere('o "+" que separa as seleções não conta', linhas(le('Roma x Lazio Over 3 + Fenerbahçe', [dict(esp='futebol', tipo='total', met='gols', lado='over', linha=3), dict(esp='futebol', tipo='1x2', lado='a')])), [3, None])
confere('três números grudados com "+" ficam como o modelo leu', linhas(le('Fulano 10+8+4', [j('Fulano', 'pontos', 10)])), [10])
confere('"Acima 10" e "10+" na mesma aposta: não chuta qual é qual', linhas(le('Fulano Acima 10 Pontos, 10+ Rebotes', [j('Fulano', 'pontos', 10), j('Fulano', 'rebotes', 10)])), [10, 10])
confere('under não muda', linhas(le('Fulano -10 Pontos, 10+ Rebotes', [j('Fulano', 'pontos', 10, 'under')])), [10])

# ---------- 2) duplo-duplo e triplo-duplo
def duplos(f):
    return [(p.get('jog'), p.get('met'), p.get('lado'), p.get('linha')) if p.get('met') in m.DUPLO else p.get('tipo') for p in f['pernas']]
D, T = lambda n: (n, 'duplo_duplo', 'over', 0.5), lambda n: (n, 'triplo_duplo', 'over', 0.5)
confere('com o nome na seleção', duplos(le('Josh Hart 10+ Rebotes, Josh Hart Duplo Duplo', [j('Josh Hart', 'rebotes', 9.5), OUTRO])), ['jogador', D('Josh Hart')])
confere('sem o nome: é o da seleção anterior, também no meio', duplos(le('Josh Hart 15+ Pontos, Duplo Duplo, 8+ Rebotes', [j('Josh Hart', 'pontos', 14.5), OUTRO, j('Josh Hart', 'rebotes', 7.5)])), ['jogador', D('Josh Hart'), 'jogador'])
confere('na frente, e em inglês', duplos(le('Josh Hart double double, Josh Hart 10+ rebounds', [OUTRO, j('Josh Hart', 'rebotes', 9.5)])), [D('Josh Hart'), 'jogador'])
confere('múltipla de jogos diferentes, com ponto no nome', duplos(le("Kel'el Ware Jr. Acima 0.5 Duplo-Duplo + Nikola Jokić Triplo Duplo", [OUTRO, OUTRO])), [D("Kel'el Ware Jr."), T('Nikola Jokić')])
confere('triplo escrito de outros jeitos, e o texto cortado', duplos(le('A B triple double + C D triplo-duplo + E F doubl...', [OUTRO, OUTRO, OUTRO])), [T('A B'), T('C D'), D('E F')])
confere('a aposta no "não" fica pra conferir à mão', duplos(le('Josh Hart Duplo Duplo: Não', [OUTRO])), ['outro'])
confere('número de seleções diferente do de pernas: não mexe', duplos(le('Josh Hart Duplo Duplo, 10+ Rebotes', [OUTRO])), ['outro'])
confere('outro mercado segue sem apuração', duplos(le('Josh Hart primeiro a pontuar', [OUTRO])), ['outro'])
confere('sem nome em lugar nenhum: não inventa', duplos(le('Duplo Duplo', [OUTRO])), ['outro'])

# ---------- 3) a dúvida que as regras respondem sai; a de verdade fica
def duvida(entrada, pernas, txt):
    return le(entrada, pernas, txt)['duvida']
confere('dúvida só do "X+" sai', [duvida('Fulano 15+ Pontos', [j('Fulano', 'pontos', 15)], x) for x in (
    "'X+' lido como 'X ou mais' (linha X-0.5); se a casa trata 15+ como over 15, a linha muda",
    '"15+" lido como 15 ou mais (linha 15, inclusive); não sei se a casa trata como mais de 14.5 ou mais de 15',
    "li 'X+' como mínimo inteiro (15+ = pelo menos 15, linha 14.5)")], ['', '', ''])
confere('dúvida só do duplo-duplo sai', duvida('Fulano 10+ Rebotes, Fulano Duplo Duplo', [j('Fulano', 'rebotes', 9.5), OUTRO], "'Duplo Duplo' é mercado de duplo-duplo (não cabe nos tipos); '10+' li como over 9.5 (mínimo de 10 inteiros)"), '')
confere('texto cortado, soma e jogador de outro time continuam pra conferir', [duvida('Fulano 15+ Pontos', [j('Fulano', 'pontos', 15)], x) for x in (
    "entrada cortada com '...': '10+ a...' li como assistências, mas pode ser outra estatística",
    'mercado diz soma de pontos+rebotes, mas a entrada traz linhas separadas',
    "li 'X+' como mínimo inteiro (15+ = linha 14.5); o jogador não parece ser de nenhum dos dois times do evento")],
    ["entrada cortada com '...': '10+ a...' li como assistências, mas pode ser outra estatística", 'mercado diz soma de pontos+rebotes, mas a entrada traz linhas separadas',
     'o jogador não parece ser de nenhum dos dois times do evento'])
confere('com um "outro" que sobrou, a dúvida do duplo fica', duvida('Fulano Duplo Duplo, primeiro a pontuar', [OUTRO, OUTRO], "Duplo Duplo não cabe nos tipos"), 'Duplo Duplo não cabe nos tipos')

# ---------- 4) o resultado
JOGO = {'esp': 'nba', 'id': 'x1', 'ev_id': 'x1', 'status': 'STATUS_FINAL', 'completo': True, 'estado': 'post', 'utc': datetime(2026, 12, 20, 0, tzinfo=timezone.utc),
        'dia_brt': date(2026, 12, 19), 'dia_espn': date(2026, 12, 19), 'liga': 'nba',
        'times': [{'id': '1', 'casa': True, 'nomes': ['New York Knicks'], 'placar': 110, 'linhas': [30, 30, 25, 25]}, {'id': '2', 'casa': False, 'nomes': ['Cleveland Cavaliers'], 'placar': 100, 'linhas': [25, 25, 25, 25]}]}
def joga(pts, reb, ast, roubos=0, tocos=0, fora=False):
    m.resumo = lambda jogo, jogadores=False: {'times': {}, 'linhas': {}, 'parciais': [], 'jogadores': [
        {'time': '1', 'grupo': '', 'nomes': ['Josh Hart'], 'fora': fora, 'stats': {} if fora else {'points': pts, 'rebounds': reb, 'assists': ast, 'steals': roubos, 'blocks': tocos}}]}
def resultado(entrada, pernas, duvida=''):
    a = {'id': 'z', 'entrada': entrada, 'evento': 'Knicks x Cavs', 'data_evento': '2026-12-19', 'D': date(2026, 12, 19), 'status': 'PENDING'}
    f = m.acerta_ficha({'pernas': pernas, 'duvida': duvida}, a)
    r = m.apura_aposta(a, f, {('z', k): (JOGO, 0, 'nome') for k in range(len(f['pernas']))})
    return r['status'], r['ressalvas'], r['motivo'].split('] ')[-1]
joga(10, 5, 2)
confere('10+ pontos com 10 cravados é green (antes sairia devolvida)', resultado('Josh Hart 10+ Pontos', [j('Josh Hart', 'pontos', 10)]), ('WON', [], 'Josh Hart pontos=10 over 9.5'))
joga(12, 11, 4)
confere('duplo-duplo feito', resultado('Josh Hart Duplo Duplo', [OUTRO]), ('WON', [], 'Josh Hart duplo-duplo: sim (12 pts, 11 reb, 4 ast)'))
confere('e o triplo-duplo do mesmo jogo, não', resultado('Josh Hart Triplo Duplo', [OUTRO]), ('LOST', [], 'Josh Hart triplo-duplo: não (12 pts, 11 reb, 4 ast)'))
joga(18, 9, 9)
confere('duplo-duplo que faltou', resultado('Josh Hart Duplo Duplo', [OUTRO])[0], 'LOST')
joga(12, 10, 10)
confere('triplo-duplo feito', resultado('Josh Hart 10+ Rebotes, Triplo Duplo', [j('Josh Hart', 'rebotes', 10), OUTRO])[:2], ('WON', []))
joga(12, 10, 10)
doze = lambda d, pernas=None: resultado('Josh Hart Acima 11.5 Pontos', pernas or [j('Josh Hart', 'pontos', 11.5)], d)[:2]
confere('só o nome do time veio cortado, e o jogador estava no jogo achado: não precisa conferir', [doze(d) for d in (
    "evento cortado com '...'; li o segundo time como Phoenix Suns", "evento cortado ('New Yor...'); li como New York Knicks", "evento cortado ('Bro...'); assumi Brooklyn Nets",
    "evento cortado ('Los Angeles La...'); li como Lakers, mas pode ser Clippers")], [('WON', [])] * 4)
confere('com outra dúvida junto, ou com a entrada cortada, fica', [doze(d) for d in (
    "evento cortado ('New Yor...'); a 3ª seleção está cortada no texto", "entrada cortada com '...'; li como pontos", "li como New York Knicks")],
    [('WON', ['leitura com dúvida: ' + d]) for d in ("evento cortado ('New Yor...'); a 3ª seleção está cortada no texto", "entrada cortada com '...'; li como pontos", "li como New York Knicks")])
ML = {'esp': 'nba', 'a': 'Knicks', 'b': 'Cavaliers', 'tipo': 'vencedor', 'lado': 'a'}
confere('aposta no time, com o time cortado: fica', doze("evento cortado ('Cle...'); li como Cleveland Cavaliers", [ML]), ('WON', ["leitura com dúvida: evento cortado ('Cle...'); li como Cleveland Cavaliers"]))
joga(4, 12, 3, tocos=10)
confere('tocos e roubos também contam', resultado('Josh Hart Duplo Duplo', [OUTRO]), ('WON', [], 'Josh Hart duplo-duplo: sim (4 pts, 12 reb, 3 ast, 10 tocos)'))
joga(0, 0, 0, fora=True)
confere('não jogou: devolvida, pra conferir na casa', resultado('Josh Hart Duplo Duplo', [OUTRO])[0], 'VOID')
m.resumo = lambda jogo, jogadores=False: {'times': {}, 'linhas': {}, 'parciais': [], 'jogadores': [{'time': '1', 'grupo': '', 'nomes': ['Josh Hart'], 'fora': False, 'stats': {'points': 12}}]}
a = {'id': 'z', 'entrada': 'Josh Hart Duplo Duplo', 'data_evento': '2026-12-19', 'D': date(2026, 12, 19), 'status': 'PENDING'}
confere('a fonte ainda sem os números: espera, não desiste', m.apura_aposta(a, m.acerta_ficha({'pernas': [OUTRO], 'duvida': ''}, a), {('z', 0): (JOGO, 0, 'nome')})['classe'], 'sem_dado')

# ---------- 5) a aposta que o robô já tinha largado por causa do duplo-duplo volta pra fila; a marcada, não
def linha(**k):
    return dict({'ficha': {'pernas': [copy.deepcopy(OUTRO)], 'duvida': ''}, 'final': True, 'classe': 'mercado', 'status_proposto': None, 'proxima_em': 'x'}, **k)
L = {'a': linha(), 'b': linha(), 'c': linha(classe='sem_jogo'), 'd': linha()}
APS = [{'id': 'a', 'entrada': 'Josh Hart Duplo Duplo', 'status': 'PENDING'}, {'id': 'b', 'entrada': 'Josh Hart Duplo Duplo', 'status': 'LOST'},
       {'id': 'c', 'entrada': 'Josh Hart Duplo Duplo', 'status': 'PENDING'}, {'id': 'd', 'entrada': 'Josh Hart primeiro a pontuar', 'status': 'PENDING'}, {'id': 'e', 'entrada': 'x', 'status': 'PENDING'}]
m.acerta_linhas(APS, L)
confere('volta pra fila só a em aberto largada por isso', {k: (l['final'], l['proxima_em'], l['ficha']['pernas'][0]['tipo']) for k, l in L.items()},
        {'a': (False, None, 'jogador'), 'b': (True, 'x', 'jogador'), 'c': (True, 'x', 'jogador'), 'd': (True, 'x', 'outro')})

print('\nFALHAS:', falhas)
sys.exit(1 if falhas else 0)
