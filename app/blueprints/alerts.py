"""Alerta en vivo por polling (D3): GET /api/alerts y POST /api/alerts/ack.

El front consulta cada 3 s con una pantalla de cobro abierta y cada 15 s en el
resto; guarda los ids que ya sonaron y los reconoce al cerrarlos.
"""

from __future__ import annotations

from flask import Blueprint, jsonify

from ..http import bool_arg, int_arg, parse_body
from ..schemas.sales import AckIn, serialize_alert
from ..security import login_required
from ..services.alerts import MAX_ALERTS, acknowledge, list_alerts
from ..timeutil import iso_z, utcnow

bp = Blueprint("alerts", __name__)


@bp.route("/api/alerts", methods=["GET"])
@login_required
def get_alerts():
    unacked = bool_arg("unacked")
    items = list_alerts(
        only_unread=True if unacked is None else unacked,
        limit=int_arg("limit", MAX_ALERTS, minimum=1, maximum=100),
    )
    return jsonify({"items": [serialize_alert(a) for a in items], "server_time": iso_z(utcnow())})


@bp.route("/api/alerts/ack", methods=["POST"])
@login_required
def ack():
    payload = parse_body(AckIn)
    acknowledge([i for i in payload.ids if 0 < i <= 2_147_483_647])
    return "", 204
