from datetime import datetime

from app import agenda, ajustes, whatsapp
from app.models import Post, Status


def test_proximo_horario_pula_ocupados(db):
    ajustes.definir(db, "horarios", "12:00,19:00")
    # 27/11 10:00 em São Paulo = 13:00 UTC
    base = agenda.de_local(datetime(2026, 11, 27, 10, 0))
    primeiro = agenda.proximo_horario_livre(db, depois_de=base)
    assert agenda.para_local(primeiro).strftime("%d %H:%M") == "27 12:00"

    db.add(Post(status=Status.APROVADO, agendado_para=primeiro, midias=[{"x": 1}]))
    db.commit()
    segundo = agenda.proximo_horario_livre(db, depois_de=base)
    assert agenda.para_local(segundo).strftime("%d %H:%M") == "27 19:00"

    db.add(Post(status=Status.APROVADO, agendado_para=segundo))
    db.commit()
    terceiro = agenda.proximo_horario_livre(db, depois_de=base)
    assert agenda.para_local(terceiro).strftime("%d %H:%M") == "28 12:00"


def test_horarios_invalidos(db):
    ajustes.definir(db, "horarios", "25:00")
    try:
        ajustes.horarios(db)
    except ValueError:
        return
    raise AssertionError("deveria recusar 25:00")


def test_interpretar_comandos():
    assert whatsapp.interpretar("1 12") == whatsapp.Comando("aprovar", 12)
    assert whatsapp.interpretar("OK #7") == whatsapp.Comando("aprovar", 7)
    assert whatsapp.interpretar("ok").acao == "aprovar"
    assert whatsapp.interpretar("2 3") == whatsapp.Comando("nova_legenda", 3)
    assert whatsapp.interpretar("descartar 9") == whatsapp.Comando("descartar", 9)
    c = whatsapp.interpretar("legenda 5: Texto novo aqui")
    assert (c.acao, c.post_id, c.texto) == ("legenda", 5, "Texto novo aqui")
    c = whatsapp.interpretar("/ideia games melhores mapas de CS2")
    assert (c.acao, c.nicho, c.texto) == ("ideia", "games", "melhores mapas de CS2")
    c = whatsapp.interpretar("/post dev reels 3 dicas de git")
    assert (c.acao, c.nicho, c.formato, c.texto) == ("post", "dev", "reels", "3 dicas de git")
    assert whatsapp.interpretar("status").acao == "status"
    assert whatsapp.interpretar("bom dia").acao == "ajuda"


def _evento(jid, texto, from_me=False, alt=None):
    chave = {"remoteJid": jid, "fromMe": from_me}
    if alt:
        chave["remoteJidAlt"] = alt
    return {"event": "messages.upsert", "data": {"key": chave, "message": {"conversation": texto}}}


def test_extrair_mensagem():
    m = whatsapp.extrair_mensagem(_evento("5511988887777@s.whatsapp.net", " ok 3 "))
    assert (m.numero, m.texto) == ("5511988887777", "ok 3")
    assert whatsapp.extrair_mensagem(_evento("5511988887777@s.whatsapp.net", "x", from_me=True)) is None
    m = whatsapp.extrair_mensagem(_evento("12345@lid", "ok", alt="5511988887777@s.whatsapp.net"))
    assert m.numero == "5511988887777"
    assert whatsapp.extrair_mensagem({"event": "connection.update", "data": {}}) is None


def test_e_admin_aceita_sem_nono_digito():
    assert whatsapp.e_admin("5511988887777")
    assert whatsapp.e_admin("551188887777")
    assert not whatsapp.e_admin("5521988887777")
    assert not whatsapp.e_admin("5511900000000")
