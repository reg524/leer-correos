import streamlit as st
import xml.etree.ElementTree as ET
import pandas as pd
import zipfile
import email
from email import policy
from bs4 import BeautifulSoup
import re
import io
from pathlib import Path

st.set_page_config(page_title="Leer Correos - Clasificador de Gastos", layout="wide")
st.title("📂 Leer Correos — Clasificador de Gastos (.EML / .XML / .ZIP)")

CARPETA_CORREOS = Path(__file__).resolve().parent / "correos a leer"
CARPETA_CORREOS.mkdir(parents=True, exist_ok=True)

REGLAS_GASTOS = {
    "Combustible y Transporte": [
        "gasolina", "diesel", "combustible", "estacion de servicio",
        "peaje", "uber", "parqueo"
    ],
    "Servicios Públicos y Telecom": [
        "ice", "kolbi", "aya", "agua", "cnfl", "esph",
        "jasec", "internet", "electricidad", "telefonia"
    ],
    "Suministros y Papelería": [
        "papel", "tinta", "toner", "libreria", "oficina",
        "insumos", "lapicero"
    ],
    "Alimentación y Viáticos": [
        "restaurante", "soda", "cafe", "almuerzo", "supermercado",
        "alimentacion", "comida", "cerveceria"
    ],
    "Mantenimiento y Ferretería": [
        "ferreteria", "reparacion", "mantenimiento", "repuestos",
        "pintura", "tornillo"
    ],
    "Servicios Profesionales": [
        "honorarios", "consultoria", "contabilidad", "legal",
        "abogado", "auditoria"
    ],
    "Seguros y Bancarios": [
        "ins", "seguro", "poliza", "comision bancaria",
        "banco", "bac", "sinpe", "transferencia"
    ]
}

def clasificar_gasto(detalle, proveedor):
    texto = f"{detalle} {proveedor}".lower()
    for categoria, palabras in REGLAS_GASTOS.items():
        if any(p in texto for p in palabras):
            return categoria
    return "Otros / Por Clasificar"

def procesar_xml_bytes(contenido_bytes, nombre_archivo, origen_correo=""):
    try:
        root = ET.fromstring(contenido_bytes)
        tag_raiz = root.tag.split("}")[-1]

        if tag_raiz not in [
            "FacturaElectronica",
            "TiqueteElectronico",
            "NotaCreditoElectronica",
            "FacturaElectronicaCompra"
        ]:
            return None

        ns_uri = root.tag.split("}")[0].strip("{")
        ns = {"fe": ns_uri}

        def get_text(path):
            el = root.find(path, ns)
            return el.text.strip() if el is not None and el.text else ""

        emisor_nombre = get_text(".//fe:Emisor/fe:Nombre")
        emisor_cedula = get_text(".//fe:Emisor/fe:Identificacion/fe:Numero")
        receptor_nombre = get_text(".//fe:Receptor/fe:Nombre") or "Sin Receptor (Tiquete)"
        receptor_cedula = get_text(".//fe:Receptor/fe:Identificacion/fe:Numero") or "N/A"

        fecha = get_text(".//fe:FechaEmision")[:10]
        consecutivo = get_text(".//fe:NumeroConsecutivo")
        moneda = get_text(".//fe:ResumenFactura/fe:CodigoTipoMoneda/fe:CodigoMoneda") or "CRC"

        subtotal = float(get_text(".//fe:ResumenFactura/fe:TotalVentaNeta") or 0)
        total_iva = float(get_text(".//fe:ResumenFactura/fe:TotalImpuesto") or 0)
        total_comprobante = float(get_text(".//fe:ResumenFactura/fe:TotalComprobante") or 0)

        signo = -1 if tag_raiz == "NotaCreditoElectronica" else 1

        detalles = [
            d.text.strip()
            for d in root.findall(".//fe:DetalleServicio/fe:LineaDetalle/fe:Detalle", ns)
            if d.text
        ]
        descripcion = " | ".join(detalles)
        categoria = clasificar_gasto(descripcion, emisor_nombre)

        return {
            "Empresa": receptor_nombre,
            "Cedula_Empresa": receptor_cedula,
            "Tipo_Gasto": categoria,
            "Fecha": fecha,
            "Tipo_Doc": tag_raiz,
            "Consecutivo": consecutivo,
            "Proveedor": emisor_nombre,
            "Cedula_Proveedor": emisor_cedula,
            "Detalle": descripcion,
            "Moneda": moneda,
            "Subtotal": subtotal * signo,
            "IVA": total_iva * signo,
            "Monto_Total": total_comprobante * signo,
            "Archivo_XML": nombre_archivo,
            "Correo_EML": origen_correo
        }
    except Exception:
        return None

def limpiar_html(html_str):
    try:
        sopa = BeautifulSoup(html_str, "html.parser")
        for tag in sopa(["script", "style"]):
            tag.decompose()
        lineas = [line.strip() for line in sopa.get_text("\n").splitlines() if line.strip()]
        return "\n".join(lineas)
    except Exception:
        return html_str

def _buscar_campo(texto, etiquetas):
    for etq in etiquetas:
        patron = rf"(?im)^\s*{re.escape(etq)}\s*:\s*(.+)$"
        m = re.search(patron, texto)
        if m:
            return m.group(1).strip()
    return ""

def _parsear_monto_y_moneda(texto):
    m_mon = re.search(
        r"(?im)^\s*Monto\s*:\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)\s*(CRC|USD|EUR|₡|\$)?\s*$",
        texto
    )
    if m_mon:
        raw_num = m_mon.group(1).replace(",", "")
        mon_raw = (m_mon.group(2) or "").upper()
        moneda = "USD" if mon_raw in ("USD", "$") else "CRC"
        try:
            return float(raw_num), moneda
        except ValueError:
            pass

    m_frase = re.search(
        r"(?i)(?:monto\s+de|por\s+un\s+monto\s+de|total\s+de|por)\s+([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)\s*(CRC|USD|₡|\$)",
        texto
    )
    if m_frase:
        num_raw = m_frase.group(1).replace(",", "")
        mon_raw = (m_frase.group(2) or "CRC").upper()
        moneda = "USD" if mon_raw in ("USD", "$") else "CRC"
        try:
            return float(num_raw), moneda
        except ValueError:
            pass

    m_any = re.search(
        r"(?i)(CRC|USD|₡|\$)\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)|([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)\s*(CRC|USD|₡|\$)",
        texto
    )
    if m_any:
        mon_raw = (m_any.group(1) or m_any.group(4) or "CRC").upper()
        num_raw = (m_any.group(2) or m_any.group(3) or "0").replace(",", "")
        moneda = "USD" if mon_raw in ("USD", "$") else "CRC"
        try:
            return float(num_raw), moneda
        except ValueError:
            pass

    return 0.0, "CRC"

def _extraer_fecha(texto, fallback=""):
    m_fecha = re.search(r"(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{2,4})", texto)
    if m_fecha:
        return m_fecha.group(1)
    return fallback[:16]

def procesar_eml_texto(info_eml, nombre_eml):
    cuerpo = info_eml["cuerpo"]
    if not cuerpo:
        return None

    empresa = _buscar_campo(cuerpo, ["Nombre", "Empresa", "Cliente", "Titular"])
    if not empresa:
        m_dom = re.search(r"@([a-zA-Z0-9.-]+)", info_eml["remitente"])
        empresa = m_dom.group(1) if m_dom else "Empresa por identificar"

    alias = _buscar_campo(cuerpo, ["Alias", "Comercio", "Establecimiento", "Beneficiario"])
    descripcion_campo = _buscar_campo(cuerpo, ["Descripción", "Descripcion", "Detalle", "Concepto"])
    fecha_raw = _buscar_campo(cuerpo, ["Fecha de Pago", "Fecha de Transacción", "Fecha"])
    fecha = _extraer_fecha(fecha_raw or cuerpo, info_eml["fecha_correo"])

    monto, moneda = _parsear_monto_y_moneda(cuerpo)

    m_conc = re.search(r"(?is)por\s+concepto\s+de\s*(.+)", cuerpo)
    concepto_sinpe = m_conc.group(1).strip().splitlines()[0].strip() if m_conc else ""

    if monto == 0.0 and not alias and not descripcion_campo and not concepto_sinpe:
        return None

    detalle_unido = " | ".join([
        x for x in [alias, descripcion_campo, concepto_sinpe, info_eml["asunto"]] if x
    ])
    proveedor_detectado = alias or info_eml["remitente"]
    categoria = clasificar_gasto(detalle_unido, proveedor_detectado)

    return {
        "Empresa": empresa,
        "Cedula_Empresa": "N/A",
        "Tipo_Gasto": categoria,
        "Fecha": fecha,
        "Tipo_Doc": "Correo_EML_Texto",
        "Consecutivo": _buscar_campo(cuerpo, ["Número de Autorización", "Autorización Entidad", "Referencia"]) or nombre_eml,
        "Proveedor": proveedor_detectado,
        "Cedula_Proveedor": "N/A",
        "Detalle": detalle_unido,
        "Moneda": moneda,
        "Subtotal": monto,
        "IVA": 0.0,
        "Monto_Total": monto,
        "Archivo_XML": "(Sin XML - leido desde EML)",
        "Correo_EML": nombre_eml
    }

def extraer_contenido_eml_bytes(contenido_bytes):
    xmls_extraidos = []
    pdfs_encontrados = []
    otros_adjuntos = []
    texto_plano = ""
    texto_html = ""

    msg = email.message_from_bytes(contenido_bytes, policy=policy.default)

    asunto = msg.get("subject", "(Sin asunto)")
    remitente = msg.get("from", "(Sin remitente)")
    fecha_correo = msg.get("date", "")

    for parte in msg.walk():
        if parte.is_multipart():
            continue

        content_type = parte.get_content_type()
        nombre_adjunto = parte.get_filename() or ""
        contenido = parte.get_payload(decode=True)

        if nombre_adjunto and contenido:
            nombre_lower = nombre_adjunto.lower()
            if nombre_lower.endswith(".xml"):
                xmls_extraidos.append((nombre_adjunto, contenido))
            elif nombre_lower.endswith(".pdf"):
                pdfs_encontrados.append(nombre_adjunto)
            elif nombre_lower.endswith(".zip"):
                try:
                    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
                        for interno in z.namelist():
                            interno_low = interno.lower()
                            if interno_low.endswith(".xml"):
                                xmls_extraidos.append((f"{nombre_adjunto}/{interno}", z.read(interno)))
                            elif interno_low.endswith(".pdf"):
                                pdfs_encontrados.append(f"{nombre_adjunto}/{interno}")
                except zipfile.BadZipFile:
                    otros_adjuntos.append(nombre_adjunto)
            else:
                otros_adjuntos.append(nombre_adjunto)
        elif content_type == "text/plain" and contenido and not texto_plano:
            charset = parte.get_content_charset() or "utf-8"
            texto_plano = contenido.decode(charset, errors="replace")
        elif content_type == "text/html" and contenido and not texto_html:
            charset = parte.get_content_charset() or "utf-8"
            texto_html = limpiar_html(contenido.decode(charset, errors="replace"))

    cuerpo_final = texto_plano.strip() if texto_plano.strip() else texto_html.strip()

    return {
        "asunto": asunto,
        "remitente": remitente,
        "fecha_correo": fecha_correo,
        "xmls": xmls_extraidos,
        "pdfs": pdfs_encontrados,
        "otros_adjuntos": otros_adjuntos,
        "cuerpo": cuerpo_final
    }

def procesar_fuentes(archivos_subidos, carpeta_local: Path):
    registros = []
    claves_vistas = set()
    diagnosticos_eml = []
    total_pdfs = 0

    fuentes = []
    for ruta in sorted(carpeta_local.rglob("*")):
        if ruta.is_file() and ruta.name != ".gitkeep":
            fuentes.append((ruta.name, ruta.read_bytes()))

    if archivos_subidos:
        for f in archivos_subidos:
            fuentes.append((f.name, f.read()))

    for nombre, raw_bytes in fuentes:
        sufijo = Path(nombre).suffix.lower()

        if sufijo == ".eml":
            info = extraer_contenido_eml_bytes(raw_bytes)
            total_pdfs += len(info["pdfs"])
            diagnosticos_eml.append((nombre, info))

            xml_valido = False
            for idx, (nombre_xml, bytes_xml) in enumerate(info["xmls"], start=1):
                datos = procesar_xml_bytes(bytes_xml, nombre_xml, origen_correo=nombre)
                if datos:
                    xml_valido = True
                    clave = datos["Consecutivo"] or f"{nombre}_{idx}"
                    if clave not in claves_vistas:
                        claves_vistas.add(clave)
                        registros.append(datos)

            if not xml_valido:
                datos_txt = procesar_eml_texto(info, nombre)
                if datos_txt:
                    clave_txt = f"TXT_{nombre}_{datos_txt['Consecutivo']}_{datos_txt['Monto_Total']}"
                    if clave_txt not in claves_vistas:
                        claves_vistas.add(clave_txt)
                        registros.append(datos_txt)

        elif sufijo == ".xml":
            datos = procesar_xml_bytes(raw_bytes, nombre, origen_correo="Archivo directo")
            if datos:
                clave = datos["Consecutivo"] or nombre
                if clave not in claves_vistas:
                    claves_vistas.add(clave)
                    registros.append(datos)

        elif sufijo == ".zip":
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
                    for idx, interno in enumerate(z.namelist(), start=1):
                        interno_low = interno.lower()
                        if interno_low.endswith(".xml"):
                            datos = procesar_xml_bytes(z.read(interno), interno, origen_correo=nombre)
                            if datos:
                                clave = datos["Consecutivo"] or f"{nombre}_{idx}"
                                if clave not in claves_vistas:
                                    claves_vistas.add(clave)
                                    registros.append(datos)
                        elif interno_low.endswith(".eml"):
                            raw_eml = z.read(interno)
                            info_z = extraer_contenido_eml_bytes(raw_eml)
                            total_pdfs += len(info_z["pdfs"])
                            diagnosticos_eml.append((f"{nombre}/{interno}", info_z))

                            xml_z_valido = False
                            for x_i, (n_xml, b_xml) in enumerate(info_z["xmls"], start=1):
                                datos = procesar_xml_bytes(b_xml, n_xml, origen_correo=interno)
                                if datos:
                                    xml_z_valido = True
                                    clave = datos["Consecutivo"] or f"{interno}_{x_i}"
                                    if clave not in claves_vistas:
                                        claves_vistas.add(clave)
                                        registros.append(datos)

                            if not xml_z_valido:
                                datos_z_txt = procesar_eml_texto(info_z, interno)
                                if datos_z_txt:
                                    clave_z = f"TXT_{interno}_{datos_z_txt['Consecutivo']}_{datos_z_txt['Monto_Total']}"
                                    if clave_z not in claves_vistas:
                                        claves_vistas.add(clave_z)
                                        registros.append(datos_z_txt)
            except zipfile.BadZipFile:
                st.warning(f"Archivo ZIP no válido: {nombre}")

    return pd.DataFrame(registros), diagnosticos_eml, total_pdfs

st.markdown(
    "Arrastra o selecciona aquí tus archivos **`.eml`**, **`.xml`** o un **`.zip`**. "
    "Si ejecutas la aplicación en tu PC, también lee automáticamente la carpeta local **`correos a leer`**."
)

archivos_subidos = st.file_uploader(
    "Subir correos o comprobantes (.eml, .xml, .zip)",
    type=["eml", "xml", "zip"],
    accept_multiple_files=True
)

df, diagnosticos_eml, total_pdfs = procesar_fuentes(archivos_subidos, CARPETA_CORREOS)

if diagnosticos_eml or total_pdfs > 0:
    st.info(
        f"Correos `.eml` procesados: **{len(diagnosticos_eml)}** | "
        f"Adjuntos `.pdf` detectados: **{total_pdfs}**"
    )

if diagnosticos_eml:
    with st.expander("🔍 Ver diagnóstico detallado de correos .eml"):
        for nombre_eml, info in diagnosticos_eml:
            todos_adj = [n for n, _ in info["xmls"]] + info["pdfs"] + info["otros_adjuntos"]
            st.markdown(f"**📧 {nombre_eml}** — Asunto: *{info['asunto']}*")
            st.write(f"**De:** {info['remitente']} | **Adjuntos:** {todos_adj if todos_adj else 'Ninguno'}")
            st.text_area(
                "Contenido del correo:",
                value=info["cuerpo"][:2000] if info["cuerpo"] else "(Sin texto legible en el cuerpo)",
                height=140,
                key=f"prev_{nombre_eml}"
            )
            st.divider()

if df.empty:
    st.warning("Aún no hay comprobantes procesados. Sube tus archivos `.eml`, `.xml` o `.zip` arriba.")
else:
    col1, col2 = st.columns(2)
    with col1:
        empresas = ["Todas"] + sorted(df["Empresa"].unique().tolist())
        empresa_sel = st.selectbox("Filtrar por Empresa:", empresas)
    with col2:
        monedas = ["Todas"] + sorted(df["Moneda"].unique().tolist())
        moneda_sel = st.selectbox("Filtrar por Moneda:", monedas)

    df_filtrado = df.copy()
    if empresa_sel != "Todas":
        df_filtrado = df_filtrado[df_filtrado["Empresa"] == empresa_sel]
    if moneda_sel != "Todas":
        df_filtrado = df_filtrado[df_filtrado["Moneda"] == moneda_sel]

    st.subheader("1. Resumen por Empresa y Tipo de Gasto")
    resumen = df_filtrado.groupby(
        ["Empresa", "Moneda", "Tipo_Gasto"], as_index=False
    )[["Subtotal", "IVA", "Monto_Total"]].sum()
    st.dataframe(resumen, width="stretch")

    st.subheader("2. Detalle de Gastos (edita Empresa o Tipo de Gasto si lo deseas)")
    categorias_opciones = list(REGLAS_GASTOS.keys()) + ["Otros / Por Clasificar"]
    df_editado = st.data_editor(
        df_filtrado,
        column_config={
            "Empresa": st.column_config.TextColumn("Empresa", required=True),
            "Tipo_Gasto": st.column_config.SelectboxColumn(
                "Tipo de Gasto", options=categorias_opciones, required=True
            )
        },
        width="stretch",
        num_rows="fixed"
    )

    resumen_final = df_editado.groupby(
        ["Empresa", "Moneda", "Tipo_Gasto"], as_index=False
    )[["Subtotal", "IVA", "Monto_Total"]].sum()

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        resumen_final.to_excel(writer, sheet_name="Resumen_Gastos", index=False)
        df_editado.to_excel(writer, sheet_name="Detalle_Facturas", index=False)
        for emp, grupo in df_editado.groupby("Empresa"):
            hoja = (
                emp[:28]
                .replace("/", "-")
                .replace("*", "")
                .replace(":", "")
                .replace("?", "")
                .replace("[", "")
                .replace("]", "")
            )
            grupo.to_excel(writer, sheet_name=hoja or "Empresa", index=False)

    st.download_button(
        label="📥 Descargar Reporte en Excel (.xlsx)",
        data=buffer.getvalue(),
        file_name="Reporte_Gastos_Clasificados.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
