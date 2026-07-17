"""
Monster High Drop Watcher  -  AWS Lambda function
=================================================

Weekend Agent Challenge (AWS Builder Center)

Qué hace, en una corrida:
  1. Descarga la colección Monster High de Mattel Creations (JSON de Shopify).
  2. Arma el estado actual: por cada producto -> titulo, precio, disponible.
  3. Lee el estado anterior guardado en S3.
  4. Compara y detecta: productos NUEVOS, RESTOCK (pasa a disponible),
     AGOTADO (pasa a no disponible) y CAMBIOS DE PRECIO.
  5. Si hay algo, le pide a Amazon Bedrock (Nova) que redacte un correo simpatico.
  6. Envia el correo por Amazon SNS.
  7. Guarda el estado actual en S3 para la proxima comparacion.

Variables de entorno que espera (se configuran en la consola de Lambda):
  BUCKET_NAME     -> nombre de tu bucket S3           (ej. mh-watcher-nelson)
  STATE_KEY       -> nombre del archivo de estado      (ej. monster_high_state.json)
  SNS_TOPIC_ARN   -> ARN del topic SNS al que publica
  MODEL_ID        -> id del modelo Bedrock             (ej. amazon.nova-lite-v1:0)
  COLLECTION_URL  -> https://creations.mattel.com/collections/monster-high/products.json

No necesita librerias externas: solo usa boto3 (ya viene en Lambda) y la
biblioteca estandar de Python. Runtime recomendado: Python 3.12.
"""

import json
import os
import urllib.request

import boto3

# ---------------------------------------------------------------------------
# Configuracion (se lee de las variables de entorno, con valores por defecto)
# ---------------------------------------------------------------------------
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
STATE_KEY = os.environ.get("STATE_KEY", "monster_high_state.json")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")
MODEL_ID = os.environ.get("MODEL_ID", "amazon.nova-lite-v1:0")
COLLECTION_URL = os.environ.get(
    "COLLECTION_URL",
    "https://creations.mattel.com/collections/monster-high/products.json",
)

s3 = boto3.client("s3")
sns = boto3.client("sns")
bedrock = boto3.client("bedrock-runtime")


# ---------------------------------------------------------------------------
# 1. Descargar la coleccion (con paginacion, por si hay muchos productos)
# ---------------------------------------------------------------------------
def fetch_products():
    """Devuelve la lista completa de productos de la coleccion Monster High."""
    all_products = []
    page = 1
    while True:
        url = f"{COLLECTION_URL}?limit=250&page={page}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (MonsterHighWatcher AWS Lambda)"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        products = data.get("products", [])
        if not products:
            break
        all_products.extend(products)
        if len(products) < 250:      # ultima pagina
            break
        page += 1
        if page > 10:                # tope de seguridad
            break
    return all_products


# ---------------------------------------------------------------------------
# 2. Convertir la lista de productos en un "estado" simple y comparable
# ---------------------------------------------------------------------------
def build_state(products):
    """
    Devuelve un dict:  handle -> {title, price, available}
    'available' es True si CUALQUIER variante esta disponible.
    """
    state = {}
    for p in products:
        variants = p.get("variants", [])
        price = variants[0].get("price") if variants else None
        available = any(v.get("available") for v in variants)
        state[p["handle"]] = {
            "title": p.get("title", p["handle"]),
            "price": price,
            "available": available,
        }
    return state


# ---------------------------------------------------------------------------
# 3. Leer / guardar el estado anterior en S3
# ---------------------------------------------------------------------------
def load_previous_state():
    try:
        obj = s3.get_object(Bucket=BUCKET_NAME, Key=STATE_KEY)
        return json.loads(obj["Body"].read().decode("utf-8"))
    except s3.exceptions.NoSuchKey:
        return None          # primera corrida
    except Exception as e:
        print(f"Aviso: no se pudo leer el estado anterior: {e}")
        return None


def save_state(state):
    s3.put_object(
        Bucket=BUCKET_NAME,
        Key=STATE_KEY,
        Body=json.dumps(state, ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )


# ---------------------------------------------------------------------------
# 4. Comparar los dos estados y listar los cambios
# ---------------------------------------------------------------------------
def diff_states(old, new):
    changes = {
        "nuevos": [],
        "restock": [],
        "agotado": [],
        "precio": [],
    }
    for handle, cur in new.items():
        prev = old.get(handle)
        if prev is None:
            changes["nuevos"].append(cur)
            continue
        if not prev["available"] and cur["available"]:
            changes["restock"].append(cur)
        if prev["available"] and not cur["available"]:
            changes["agotado"].append(cur)
        if prev.get("price") != cur.get("price"):
            changes["precio"].append(
                {**cur, "precio_anterior": prev.get("price")}
            )
    return changes


def has_changes(changes):
    return any(changes[k] for k in changes)


# ---------------------------------------------------------------------------
# 5. Redactar el correo con Bedrock (con un plan B por si algo falla)
# ---------------------------------------------------------------------------
def build_plain_summary(changes):
    """Resumen de texto simple, tambien sirve de plan B si Bedrock falla."""
    lines = []
    if changes["nuevos"]:
        lines.append("NUEVOS PRODUCTOS:")
        for c in changes["nuevos"]:
            lines.append(f"  - {c['title']} (${c['price']})")
    if changes["restock"]:
        lines.append("\nVOLVIERON A ESTAR DISPONIBLES:")
        for c in changes["restock"]:
            lines.append(f"  - {c['title']} (${c['price']})")
    if changes["agotado"]:
        lines.append("\nSE AGOTARON:")
        for c in changes["agotado"]:
            lines.append(f"  - {c['title']}")
    if changes["precio"]:
        lines.append("\nCAMBIOS DE PRECIO:")
        for c in changes["precio"]:
            lines.append(
                f"  - {c['title']}: antes ${c['precio_anterior']} -> ahora ${c['price']}"
            )
    lines.append("\nVer todo: https://creations.mattel.com/pages/monster-high")
    return "\n".join(lines)


def write_email_with_bedrock(changes):
    plain = build_plain_summary(changes)
    prompt = (
        "Eres un asistente que avisa a un coleccionista sobre novedades de "
        "munecas Monster High en la tienda Mattel Creations. Con la siguiente "
        "lista de cambios detectados hoy, escribe un correo breve, claro y con "
        "un toque entusiasta (en espanol). No inventes productos ni precios: "
        "usa solo lo que aparece abajo. Termina con el enlace a la tienda.\n\n"
        f"Cambios detectados:\n{plain}"
    )
    try:
        resp = bedrock.converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 500, "temperature": 0.7},
        )
        return resp["output"]["message"]["content"][0]["text"]
    except Exception as e:
        print(f"Aviso: Bedrock fallo, uso el resumen simple. Detalle: {e}")
        return plain


# ---------------------------------------------------------------------------
# 6. Enviar el correo por SNS
# ---------------------------------------------------------------------------
def send_email(subject, body):
    sns.publish(TopicArn=SNS_TOPIC_ARN, Subject=subject[:100], Message=body)


# ---------------------------------------------------------------------------
# Handler principal (esto es lo que ejecuta AWS Lambda)
# ---------------------------------------------------------------------------
def lambda_handler(event, context):
    products = fetch_products()
    current = build_state(products)
    print(f"Productos Monster High encontrados: {len(current)}")

    previous = load_previous_state()

    # Primera corrida: no hay con que comparar. Guardamos la base y avisamos.
    if previous is None:
        save_state(current)
        send_email(
            "Monster High Watcher: monitoreo iniciado",
            f"Listo. Estoy vigilando {len(current)} productos de Monster High "
            f"en Mattel Creations. Te avisare cuando algo cambie.\n\n"
            f"https://creations.mattel.com/pages/monster-high",
        )
        return {"status": "baseline_creado", "productos": len(current)}

    changes = diff_states(previous, current)

    if has_changes(changes):
        body = write_email_with_bedrock(changes)
        n = sum(len(changes[k]) for k in changes)
        send_email(f"Monster High: {n} novedad(es) hoy", body)
        save_state(current)
        return {"status": "cambios_enviados", "total_cambios": n}

    # Sin novedades: guardamos igual (por si cambio algo menor) y no molestamos.
    save_state(current)
    print("Sin novedades hoy. No se envia correo.")
    return {"status": "sin_cambios"}


# ---------------------------------------------------------------------------
# Prueba local (no se ejecuta dentro de Lambda)
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    prods = fetch_products()
    st = build_state(prods)
    print(f"Se leyeron {len(st)} productos.")
    for h, v in list(st.items())[:5]:
        print(f"  - {v['title']} | ${v['price']} | disponible={v['available']}")
