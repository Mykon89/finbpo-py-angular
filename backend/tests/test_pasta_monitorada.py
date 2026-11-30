from app.config import settings
from tests.test_extratos_seguradoras import PORTO


def test_pasta_importa_uma_vez_e_ignora_o_resto(client, corretora, tmp_path, monkeypatch):
    eid = corretora["id"]
    monkeypatch.setattr(settings, "extratos_pasta", str(tmp_path))
    monkeypatch.setattr(settings, "extratos_entidade_id", None)
    sub = tmp_path / str(eid)
    sub.mkdir()
    (sub / "PORTO_EXTRATO_17-11-2026.do").write_bytes(PORTO.encode("cp1252"))
    (sub / "boleto.pdf").write_bytes(b"%PDF-1.4 nada")
    (sub / "baixando.pdf.crdownload").write_bytes(b"x")
    (tmp_path / "solto.txt").write_text("sem entidade padrão: fica de fora")

    st = client.post(f"/api/entidades/{eid}/pasta/varrer").json()
    sit = {a["nome"].replace("\\\\", "/"): a["situacao"] for a in st["arquivos"]}
    assert sit[f"{eid}/importados/PORTO GERAIS/2026-11/PORTO GERAIS 2026-11-17 ordem 123.do"] == "importado"
    assert not (sub / "PORTO_EXTRATO_17-11-2026.do").exists()  # foi organizado com nome padrão
    assert sit[f"{eid}/boleto.pdf"] in ("ignorado", "erro")
    assert len(sit) == 2
    assert client.get(f"/api/entidades/{eid}/comissoes?mes=2026-11").json()

    (sub / "copia.do").write_bytes(PORTO.encode("cp1252"))  # mesmo conteúdo com outro nome: já processado
    st = client.post(f"/api/entidades/{eid}/pasta/varrer").json()
    assert len(st["arquivos"]) == 2

    monkeypatch.setattr(settings, "extratos_entidade_id", eid)
    st = client.post(f"/api/entidades/{eid}/pasta/varrer").json()
    assert any(a["nome"] == "solto.txt" and a["situacao"] == "ignorado" for a in st["arquivos"])


def test_upload_de_arquivo_desconhecido_vira_pergunta(client, corretora):
    eid = corretora["id"]
    r = client.post(f"/api/entidades/{eid}/extratos-comissao/importar", files=[("arquivos", ("nada.pdf", b"%PDF-1.4 nada", "application/pdf"))])
    assert r.status_code == 200 and "Central de decisões" in r.json()[0]["erro"]
    ps = client.get(f"/api/entidades/{eid}/pendencias").json()
    assert any(p["tipo"] == "arquivo" for p in ps)
