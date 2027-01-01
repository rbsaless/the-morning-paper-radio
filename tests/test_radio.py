import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import radio  # noqa: E402


class TestArtista(unittest.TestCase):
    def test_formatos_de_nome(self):
        self.assertEqual(radio.artista_de("Merle Haggard - Big City.webm"), "merle haggard")
        self.assertEqual(radio.artista_de("Conway Twitty -- Hello Darlin'.webm"), "conway twitty")
        self.assertEqual(radio.artista_de("Don Williams   Love Is On A Roll.webm"), "don williams")


class TestSaco(unittest.TestCase):
    def test_nao_repete_ate_esgotar(self):
        random.seed(7)
        estado, itens = {}, ["a.mp3", "b.mp3", "c.mp3", "d.mp3"]
        sorteados = [radio.tirar_do_saco(estado, "pre:x", itens) for _ in itens]
        self.assertEqual(sorted(sorteados), itens)

    def test_novo_ciclo_evita_o_ultimo(self):
        random.seed(7)
        estado, itens = {}, ["a.mp3", "b.mp3"]
        primeiro = radio.tirar_do_saco(estado, "pre:x", itens)
        radio.tirar_do_saco(estado, "pre:x", itens)
        terceiro = radio.tirar_do_saco(estado, "pre:x", itens, evitar=primeiro)
        self.assertNotEqual(terceiro, primeiro)

    def test_item_removido_sai_do_saco(self):
        estado = {"sacos": {"pre:x": ["sumiu.mp3", "b.mp3"]}}
        self.assertEqual(radio.tirar_do_saco(estado, "pre:x", ["a.mp3", "b.mp3"]), "b.mp3")


class TestMeta(unittest.TestCase):
    def test_falta_para_meta(self):
        self.assertEqual(radio.falta_para_meta(100 * 60, 120, 5), 15 * 60)
        self.assertEqual(radio.falta_para_meta(118 * 60, 120, 5), 0)
        self.assertEqual(radio.falta_para_meta(130 * 60, 120, 5), 0)
        self.assertEqual(radio.falta_para_meta(0, None, 5), 0)

    def test_duracao_total(self):
        self.assertEqual(radio.duracao_total([{"duracao": 60}, {"duracao": 30}, {}]), 90)


class TestConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raiz = os.path.join(os.path.dirname(__file__), "..")
        cls.cfg = json.load(open(os.path.join(raiz, "config.json"), encoding="utf-8"))
        cls.workflow = open(os.path.join(
            raiz, ".github", "workflows", "radio.yml"), encoding="utf-8").read()

    def test_metas_das_edicoes(self):
        metas = {nome: e["meta_minutos"] for nome, e in self.cfg["edicoes"].items()}
        self.assertEqual(metas, {"manha": 120, "tarde": 120, "noite": 180})

    def test_blocos_notebooklm_nas_grades(self):
        for nome, edicao in self.cfg["edicoes"].items():
            pastas = [b["pasta"] for b in edicao.get("inicio", []) + edicao.get("grade", [])
                      if b["tipo"] == "pre"]
            self.assertIn("pre/noticias", pastas, nome)
            self.assertIn("pre/esportes", pastas, nome)
    def test_grade_da_manha_definida_pelo_usuario(self):
        grade = self.cfg["edicoes"]["manha"]["grade"]
        titulos = [b["titulo"] for b in grade]
        self.assertEqual(titulos[0], "Good morning, New York")
        self.assertEqual(titulos[-1], "Wrap-up")
        # Contagem de músicas por trecho: 2, 1, 3, 1, 2 e 5 no fechamento.
        self.assertEqual([b["n"] for b in grade if b["tipo"] == "musicas"],
                         [2, 1, 3, 1, 2, 5])
        # Três intervalos com propaganda/chamadas, incluindo os jogos de Natal.
        intervalos = [b for b in grade if b["tipo"] == "intervalo"]
        self.assertEqual(len(intervalos), 3)
        material = " ".join(linha for b in intervalos for linha in b["material"])
        self.assertIn("NBA Christmas Day", material)
        self.assertIn("NFL Christmas Day", material)

    def test_vinhetas_nas_tres_edicoes(self):
        # Manhã, tarde e noite: todo bloco de músicas toca com vinheta falada.
        self.assertEqual(set(self.cfg["edicoes"]), {"manha", "tarde", "noite"})
        for nome, edicao in self.cfg["edicoes"].items():
            blocos = [b for b in edicao.get("inicio", []) + edicao.get("grade", [])
                      if b["tipo"] == "musicas"]
            self.assertTrue(blocos, nome)
            for b in blocos:
                self.assertTrue(b.get("vinheta"), f"{nome}: {b['titulo']}")

    def test_workflow_sem_agendamento(self):
        # Sem schedule: gera manual ou por push nas branches do fluxo do Muse.
        self.assertIn("workflow_dispatch", self.workflow)
        self.assertNotIn("schedule:", self.workflow)
        self.assertNotIn("pull_request:", self.workflow)



class TestTarde(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raiz = os.path.join(os.path.dirname(__file__), "..")
        cls.cfg = json.load(open(os.path.join(raiz, "config.json"), encoding="utf-8"))
        cls.tarde = cls.cfg["edicoes"]["tarde"]
        cls.grade = cls.tarde.get("inicio", []) + cls.tarde.get("grade", [])

    def test_14_musicas_com_vinheta_distribuidas(self):
        musicas = [b for b in self.grade if b["tipo"] == "musicas"]
        self.assertEqual(sum(b["n"] for b in musicas), 14)
        self.assertTrue(all(b.get("vinheta") for b in musicas))
        # distribuidas: nenhum trecho com mais de 5 musicas seguidas e
        # musica aparece na abertura, no meio e no fechamento
        self.assertEqual([b["n"] for b in musicas], [2, 1, 3, 1, 2, 5])

    def test_abertura_brincalhona_preservada(self):
        abertura = self.grade[0]
        self.assertEqual(abertura["titulo"], "Welcome")
        self.assertIn("sleepy", abertura["prompt"])
        self.assertIn("coffee", abertura["prompt"])

    def test_comercial_sempre_seguido_de_musica(self):
        for i, b in enumerate(self.grade):
            if b["tipo"] == "intervalo":
                self.assertTrue(b.get("jogos"), b["titulo"])
                seguinte = self.grade[i + 1]
                self.assertEqual(seguinte["tipo"], "musicas",
                                 f"depois de {b['titulo']} vem musica")
                self.assertTrue(seguinte.get("vinheta"))

    def test_notebooklm_tarde_e_especial_curto(self):
        pres = {b["pasta"]: b for b in self.grade if b["tipo"] == "pre"}
        self.assertIn("pre/noticias", pres)
        self.assertIn("pre/esportes", pres)       # programa esportivo
        self.assertIn("pre/programas", pres)      # especial
        self.assertEqual(pres["pre/programas"]["max_segundos"], 300)
        titulos = [b["titulo"] for b in self.grade]
        self.assertIn("Sports", titulos)


class TestJogos(unittest.TestCase):
    def _jogo(self, liga, nome, horas, dia_offset=0):
        from datetime import datetime, timedelta, timezone
        base = datetime(2027, 1, 1, 16, 0, tzinfo=timezone.utc)
        return {"liga": liga, "nome": nome,
                "inicio": base + timedelta(hours=horas),
                "canal": "NBA TV" if liga == "NBA" else "Fox",
                "status": "STATUS_SCHEDULED", "dia_offset": dia_offset}

    def test_maximo_5_priorizando_nba_e_hoje(self):
        candidatos = [self._jogo("NBA", f"NBA {i}", i) for i in range(6)]
        candidatos += [self._jogo("NFL", "NFL amanha", 30, dia_offset=1)]
        escolhidos = radio.selecionar_jogos(candidatos)
        self.assertEqual(len(escolhidos), 5)
        self.assertEqual(sum(1 for j in escolhidos if j["liga"] == "NBA"), 4)
        self.assertEqual(sum(1 for j in escolhidos if j["liga"] == "NFL"), 1)
        self.assertEqual(escolhidos[0]["nome"], "NBA 0")

    def test_sem_nfl_so_nba_e_sem_jogos_vazio(self):
        candidatos = [self._jogo("NBA", f"NBA {i}", i) for i in range(3)]
        self.assertEqual(len(radio.selecionar_jogos(candidatos)), 3)
        self.assertEqual(radio.selecionar_jogos([]), [])

    def test_distribuicao_2_2_1_sem_repetir(self):
        jogos = [self._jogo("NBA", f"J{i}", i) for i in range(5)]
        partes = radio.distribuir_jogos(jogos)
        self.assertEqual([len(p) for p in partes], [2, 2, 1])
        nomes = [j["nome"] for p in partes for j in p]
        self.assertEqual(len(set(nomes)), 5)

    def test_linha_jogo_horario_et(self):
        jogo = self._jogo("NBA", "Spurs at Wizards", 6)  # 22:00 UTC = 17:00 ET
        linha = radio.linha_jogo(jogo)
        self.assertIn("5:00 PM Eastern", linha)
        self.assertIn("Spurs at Wizards", linha)


class TestGeminiVoz(unittest.TestCase):
    def test_pausa_e_trecho_maior(self):
        self.assertGreaterEqual(radio.PAUSA_TTS, 21)
        self.assertGreaterEqual(radio.MAX_CHARS_TRECHO, 5000)

    def test_sem_modelo_pro(self):
        self.assertEqual(len(radio.MODELOS_VOZ), 1)
        self.assertNotIn("pro", radio.MODELOS_VOZ[0])

    def test_orcamento_padrao_10(self):
        self.assertEqual(radio.ORCAMENTO_VOZ, 10)


class TestWorkflowNovo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raiz = os.path.join(os.path.dirname(__file__), "..")
        cls.workflow = open(os.path.join(
            raiz, ".github", "workflows", "radio.yml"), encoding="utf-8").read()

    def test_modos_e_checkpoint(self):
        for trecho in ("workflow_dispatch", "parcial", "completo", "finalizar",
                       "checkpoint-radio", "completar-radio", "gerar-radio",
                       "upload-artifact"):
            self.assertIn(trecho, self.workflow)
        self.assertNotIn("schedule:", self.workflow)


if __name__ == "__main__":
    unittest.main()
