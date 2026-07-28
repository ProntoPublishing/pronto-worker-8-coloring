"""
Worker 8 Web Server Wrapper — Doc 08 contract
==============================================

Identical shape to W3/W4/W6: POST /process + X-Webhook-Secret ->
validate -> idempotency -> claim -> 202 -> async. GET /health.
503 unconfigured secret; 401 mismatch.
"""

import logging
import os
import threading

from flask import Flask, jsonify, request

from pronto_worker_8 import ColoringProcessor, WORKER_VERSION
from qa import QA_VERSION, QAConfig

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Queue poller arm state (order 9N2x9xK). Code default is per-worker:
# lanes with stale Paid+Met backlog at conversion time ship DISARMED
# ('false') until that backlog is dispositioned -- flipping env
# QUEUE_POLL_ENABLED=true arms them without a code change. Exactly
# 'true' arms; anything else disarms.
QUEUE_POLL_DEFAULT = 'true'


def _queue_poll_enabled():
    return os.getenv('QUEUE_POLL_ENABLED',
                     QUEUE_POLL_DEFAULT).lower() == 'true'



@app.route('/health', methods=['GET'])
def health():
    return jsonify({
        'status': 'healthy',
        'service': 'worker_8_coloring',
        'version': WORKER_VERSION,
        'queue_poll': _queue_poll_enabled(),
        'qa_version': QA_VERSION,
        'qa_gating_enabled': QAConfig.from_env().gating_enabled,
    })


@app.route('/process', methods=['POST'])
def process():
    secret = os.getenv('WEBHOOK_SECRET')
    if not secret:
        logger.error("WEBHOOK_SECRET is not configured")
        return jsonify({'success': False,
                        'error': 'Server missing WEBHOOK_SECRET configuration'}), 503
    if request.headers.get('X-Webhook-Secret') != secret:
        return jsonify({'success': False, 'error': 'Invalid webhook secret'}), 401

    data = request.get_json(silent=True)
    if not data or 'service_id' not in data:
        return jsonify({'success': False,
                        'error': 'Missing service_id in request body'}), 400
    service_id = data['service_id']

    try:
        processor = ColoringProcessor()
        service = processor.airtable_client.get_service(service_id)
        if not service:
            return jsonify({'success': False,
                            'error': f'Service {service_id} not found'}), 404
        noop = processor.check_idempotency(service, service_id)
        if noop:
            return jsonify(noop), 200
        processor.claim(service_id)

        def _work():
            try:
                processor.process_service(service_id, already_claimed=True)
            except Exception:
                logger.exception(f"Async processing crashed for {service_id}")

        threading.Thread(target=_work, daemon=True).start()
        return jsonify({'success': True, 'status': 'accepted',
                        'service_id': service_id,
                        'message': 'Claimed; processing asynchronously'}), 202
    except Exception as e:
        logger.error(f"Error handling request: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500



# ---------------------------------------------------------------------------
# Order 9N2x9xK: the QUEUE POLLER -- W6's Finding-7 doorbell, fleet-wide.
# Every QUEUE_POLL_SECONDS, pick up any lane service at Status=Paid with
# Met=1 and run it through process_service, which enforces its own
# idempotency + claim; a concurrent POST claim flips Status first and
# the loser no-ops. Kills the Railway-console ritual for corrections.
# ---------------------------------------------------------------------------

def _queue_poller():
    interval = int(os.getenv('QUEUE_POLL_SECONDS', '120'))
    import time
    time.sleep(15)                       # let boot settle
    logger.info(f"queue poller up: every {interval}s "
                f"(Status=Paid + Met=1 + -COLORBOOK)")
    processor = None
    while True:
        try:
            if processor is None:
                processor = ColoringProcessor()
            ready = processor.airtable_client.list_ready_services()
            for service_id, fields in ready:
                instance = fields.get('Service Instance ID', service_id)
                logger.info(f"queue poll: picking up {instance} "
                            f"({service_id})")
                result = processor.process_service(service_id)
                logger.info(f"queue poll: {instance} -> "
                            f"{result.get('status', result)}")
        except Exception:
            logger.exception("queue poller iteration failed")
            processor = None             # rebuild clients next round
        time.sleep(interval)


if _queue_poll_enabled():
    threading.Thread(target=_queue_poller, daemon=True,
                     name="queue-poller").start()
else:
    logger.info("queue poller present but DISARMED "
                "(set QUEUE_POLL_ENABLED=true to arm)")


if __name__ == '__main__':
    port = int(os.getenv('PORT', 8080))
    app.run(host='0.0.0.0', port=port)
