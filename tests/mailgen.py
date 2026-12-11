"""Synthetic mailboxes with the traps found in old backups. No real mail: names, addresses and texts are made up.

build(out) writes, under out/:
  copy1/Mail/Local Folders/Inbox        Thunderbird mbox (+ .msf) with messages A..L (traps listed below)
  copy2/Mail/Local Folders/Inbox        a later copy of the same profile: other storage headers, CRLF
  copy2/Mail/Local Folders/Damaged      a copy of A with its headers cut short
  apple/INBOX.mbox/Messages/*.emlx      Apple Mail: A, K, and B marked deleted
  maildir/cur, maildir/new              maildir: C (trashed flag), L
  loose/*.eml                           loose files: J, and N (a message found nowhere else)
  zipped.zip                            a zip holding an mbox with F and G
  big/big.mbox                          three messages carrying the same 1 MB attachment

Traps: A normal; B expunged in Thunderbird (still in the file); C answers A; D (a mailing list) carries a
bogus References to A; E reuses A's Message-ID with other content; F has year "100"; G was sent from a
clock set to 2031; H has no Date; I has an unquoted "From " line in its body; J attaches a zip inside a
zip; K attaches the photo that is inside J's zip; L has ISO-8859-1 encoded words.
"""
import base64
import io
import os
import random
import zipfile


JPG = b"\xff\xd8\xff\xe0" + b"JFIFsynthetic-photo" * 200 + b"\xff\xd9"
inner = io.BytesIO()
with zipfile.ZipFile(inner, "w") as z:
    z.writestr("fotos/playa.jpg", JPG)
outer = io.BytesIO()
with zipfile.ZipFile(outer, "w") as z:
    z.writestr("viaje/fotos.zip", inner.getvalue())
    z.writestr("viaje/notas.txt", "Notas del viaje")


def b64(data):
    s = base64.b64encode(data).decode()
    return "\n".join(s[i:i+76] for i in range(0, len(s), 76))


def msg(mid, frm, to, subj, date, body, rcv=None, extra="", status="0001", att=None):
    h = []
    if rcv:
        h.append("Received: from mx.example.org by mail.example.net; %s" % rcv)
    h.append("X-Mozilla-Status: %s" % status)
    h.append("X-Mozilla-Status2: 00000000")
    if mid:
        h.append("Message-ID: <%s>" % mid)
    if date:
        h.append("Date: %s" % date)
    h.append("From: %s" % frm)
    h.append("To: %s" % to)
    h.append("Subject: %s" % subj)
    if extra:
        h.append(extra)
    h.append("MIME-Version: 1.0")
    if att:
        h.append('Content-Type: multipart/mixed; boundary="BOUND"')
        parts = ["--BOUND", "Content-Type: text/plain; charset=utf-8", "", body]
        for name, data, ctype in att:
            parts += ["--BOUND", "Content-Type: %s; name=\"%s\"" % (ctype, name),
                      "Content-Transfer-Encoding: base64",
                      "Content-Disposition: attachment; filename=\"%s\"" % name, "", b64(data)]
        parts.append("--BOUND--")
        text = "\n".join(h) + "\n\n" + "\n".join(parts) + "\n"
    else:
        h.append("Content-Type: text/plain; charset=utf-8")
        text = "\n".join(h) + "\n\n" + body + "\n"
    return text


A = msg("a1@example.org", "Ana Garcia <ana@example.org>", "isaac@example.net", "Cena del viernes",
        "Fri, 14 Mar 2003 10:00:00 +0100", "Hola, quedamos el viernes para cenar en el camión-bar.",
        rcv="Fri, 14 Mar 2003 10:00:05 +0100")
B = msg("b2@example.org", "Banco <avisos@bank.example>", "isaac@example.net", "Aviso borrado",
        "Sat, 15 Mar 2003 09:00:00 +0100", "Este correo fue borrado en Thunderbird pero no compactado.",
        rcv="Sat, 15 Mar 2003 09:00:02 +0100", status="0009")
C = msg("c3@example.net", "Isaac <isaac@example.net>", "Ana Garcia <ana@example.org>", "Re: Cena del viernes",
        "Fri, 14 Mar 2003 12:00:00 +0100", "Perfecto, alli nos vemos.", extra="In-Reply-To: <a1@example.org>\nReferences: <a1@example.org>")
D = msg("d4@lists.example.com", "Boletin <news@lists.example.com>", "isaac@example.net", "Ofertas de verano",
        "Tue, 10 Jun 2003 08:00:00 +0200", "Ofertas que no tienen nada que ver con la cena.",
        rcv="Tue, 10 Jun 2003 08:00:03 +0200", extra="References: <a1@example.org>\nList-Id: <ofertas.lists.example.com>")
E = msg("a1@example.org", "Pedro <pedro@example.com>", "isaac@example.net", "Factura de abril",
        "Mon, 21 Apr 2003 11:00:00 +0200", "Mensaje distinto que reutiliza el Message-ID de otro.",
        rcv="Mon, 21 Apr 2003 11:00:09 +0200")
F = msg("f6@example.org", "Luis <luis@example.org>", "isaac@example.net", "Feliz 2000",
        "Sat, 1 Jan 100 00:10:00 +0100", "Fecha con el error del ano 2000.", rcv="Sat, 1 Jan 2000 00:10:20 +0100")
G = msg("g7@example.org", "Marta <marta@example.org>", "isaac@example.net", "Reloj mal",
        "Sun, 5 Jan 2031 10:00:00 +0100", "El ordenador de Marta tenia el reloj en 2031.", rcv="Mon, 5 Jan 2004 10:00:40 +0100")
H = msg("h8@example.org", "Pablo <pablo@example.org>", "isaac@example.net", "Sin fecha",
        None, "Este mensaje no tiene cabecera Date.", rcv="Tue, 6 Jan 2004 10:00:00 +0100")
I = msg("i9@example.org", "Rosa <rosa@example.org>", "isaac@example.net", "Trampa del separador",
        "Wed, 7 Jan 2004 10:00:00 +0100", "Primera linea.\n\nFrom the start this body has an unquoted From line.\nY sigue el mismo mensaje.",
        rcv="Wed, 7 Jan 2004 10:00:30 +0100")
J = msg("j10@example.org", "Ana Garcia <ana@example.org>", "isaac@example.net", "Fotos del viaje",
        "Thu, 8 Jan 2004 10:00:00 +0100", "Te mando las fotos comprimidas.", rcv="Thu, 8 Jan 2004 10:00:30 +0100",
        att=[("viaje.zip", outer.getvalue(), "application/zip")])
K = msg("k11@example.org", "Ana Garcia <ana@example.org>", "isaac@example.net", "La foto de la playa",
        "Fri, 9 Jan 2004 10:00:00 +0100", "Otra vez la misma foto.", rcv="Fri, 9 Jan 2004 10:00:30 +0100",
        att=[("playa.jpg", JPG, "image/jpeg")])
L = msg("l12@example.org", "=?ISO-8859-1?Q?Jos=E9_Mu=F1oz?= <jose@example.org>", "isaac@example.net",
        "=?ISO-8859-1?Q?Reuni=F3n_de_ma=F1ana?=", "Sat, 10 Jan 2004 10:00:00 +0100",
        "Reunion manana a las diez.", rcv="Sat, 10 Jan 2004 10:00:30 +0100")


def mbox(path, msgs, crlf=False, sep="From - Mon Jan 12 10:00:00 2004", msf=True):
    data = "".join("%s\n%s\n" % (sep, m) for m in msgs)
    raw = data.encode("utf-8")
    if crlf:
        raw = raw.replace(b"\n", b"\r\n")
    write(path, raw)
    if msf:
        write(path + ".msf", b"// <!-- <mdb:mork:z v=\"1.4\"/> -->\n")

N = msg("n14@example.org", "Carmen <carmen@example.org>", "isaac@example.net", "Solo en un .eml",
        "Sun, 11 Jan 2004 10:00:00 +0100", "Este mensaje solo existe como fichero suelto.",
        rcv="Sun, 11 Jan 2004 10:00:30 +0100")


def build(out):
    os.makedirs(out + "/copy1/Mail/Local Folders", exist_ok=True)
    os.makedirs(out + "/copy2/Mail/Local Folders", exist_ok=True)
    mbox(out + "/copy1/Mail/Local Folders/Inbox", [A, B, C, D, E, F, G, H, I, J, K, L])
    # Second copy of the same profile years later: other storage headers, CRLF, one damaged copy of A
    A2 = A.replace("X-Mozilla-Status: 0001", "X-Mozilla-Status: 0005\nX-Mozilla-Keys: $label1")
    A_damaged = A.split("Date:")[0] + "Subject: Cena del viernes\n\nHola, quedamos el viernes para cenar en el camión-bar.\n"
    mbox(out + "/copy2/Mail/Local Folders/Inbox", [A2, C, J, K, L], crlf=True)
    mbox(out + "/copy2/Mail/Local Folders/Damaged", [A_damaged])

    apple = out + "/apple/INBOX.mbox/Messages"
    os.makedirs(apple, exist_ok=True)
    for n, (m, flags) in enumerate([(A, 0), (K, 0), (B, 2)], 1):
        emlx(apple + "/%d.emlx" % n, m, flags)
    for d in ("cur", "new", "tmp"):
        os.makedirs(out + "/maildir/" + d, exist_ok=True)
    write(out + "/maildir/cur/1073728800.M1P1.host:2,ST", C.encode())
    write(out + "/maildir/new/1073728801.M2P1.host", L.encode())
    os.makedirs(out + "/loose", exist_ok=True)
    write(out + "/loose/fotos.eml", J.encode())
    write(out + "/loose/nuevo.eml", N.encode())
    with zipfile.ZipFile(out + "/zipped.zip", "w") as z:
        z.writestr("backup/Mail/Archivo", ("From - Mon Jan 12 10:00:00 2004\n%s\nFrom - Mon Jan 12 10:00:00 2004\n%s\n"
                                           % (F, G)).encode())
    os.makedirs(out + "/big", exist_ok=True)
    pdf = b"%PDF-1.4\n" + random.Random(7).randbytes(1024 * 1024)
    big = [msg("big%d@example.org" % i, "Ana Garcia <ana@example.org>", "isaac@example.net", "Mismo PDF %d" % i,
               "Mon, 12 Jan 2004 09:0%d:00 +0100" % i, "Otra vez el informe.", att=[("informe.pdf", pdf,
               "application/pdf")]) for i in range(3)]
    mbox(out + "/big/big.mbox", big, msf=False)
    return out


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def emlx(path, m, flags):
    data = m.encode()
    plist = (b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>flags</key><integer>%d'
             b'</integer><key>date-received</key><real>1047632405</real></dict></plist>\n' % flags)
    write(path, b"%d\n" % len(data) + data + plist)
