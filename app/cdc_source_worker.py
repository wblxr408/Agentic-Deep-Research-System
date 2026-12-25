"""Bounded source-DB CDC worker with batched unnest acks and optional persistent --serve connection reuse."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys

MAX_EVENT_BYTES = 256 * 1024
MAX_BATCH = 20


def _address(endpoint):
    networks = [ipaddress.ip_network(item, strict=False) for item in endpoint['allowed_networks']]
    results = socket.getaddrinfo(endpoint['host'], endpoint['port'], type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(item[4][0] for item in results))
    if not addresses or any(not any(ipaddress.ip_address(address) in network for network in networks) for address in addresses):
        raise ValueError('cdc_endpoint_address_not_authorized')
    return addresses[0]


def _connection(endpoint, credentials):
    import psycopg2
    address = _address(endpoint)
    # If the installed libpq does not understand sslcertmode, fail closed;
    # never retry with the host's default client certificate or password file.
    return psycopg2.connect(
        host=endpoint['host'], hostaddr=address, port=endpoint['port'], dbname=endpoint['database'],
        user=credentials['username'], password=credentials['password'], sslmode='verify-full',
        sslrootcert=endpoint['ca_path'], sslcertmode='disable', gssencmode='disable', passfile=os.devnull,
        connect_timeout=8, options='-c statement_timeout=10000 -c lock_timeout=3000',
    )


def _read(conn, endpoint, consumer_id, excluded, check_ids, *, skip_snapshot_counts: bool = False):
    from psycopg2 import sql
    schema = sql.Identifier(endpoint['schema'])
    with conn.cursor() as cursor:
        query = sql.SQL('''SELECT e.event_id::text,LEFT(e.document_key,201),e.revision,LEFT(e.operation,20),
            CASE WHEN octet_length(e.title)<=800 THEN e.title ELSE NULL END,
            CASE WHEN octet_length(e.content)<={limit} THEN e.content ELSE NULL END,
            octet_length(e.title),octet_length(e.content),e.is_snapshot,e.snapshot_id::text,e.created_at
            FROM {schema}.events e WHERE NOT EXISTS (SELECT 1 FROM {schema}.acknowledgments a
                WHERE a.consumer_id=%s::uuid AND a.event_id=e.event_id)
            AND NOT (e.event_id=ANY(%s::uuid[])) ORDER BY e.created_at,e.event_id LIMIT {batch}''').format(
                schema=schema, limit=sql.Literal(MAX_EVENT_BYTES), batch=sql.Literal(MAX_BATCH),
            )
        cursor.execute(query, (consumer_id, excluded))
        rows = cursor.fetchall()
        has_snapshot_rows = any(bool(row[8]) for row in rows)
        snapshot = None
        if not skip_snapshot_counts or has_snapshot_rows:
            snapshot_query = sql.SQL('''SELECT s.snapshot_id::text,s.row_count,
                (SELECT COUNT(*) FROM {schema}.events e WHERE e.snapshot_id=s.snapshot_id),
                (SELECT COUNT(*) FROM {schema}.events e WHERE e.snapshot_id=s.snapshot_id
                    AND NOT EXISTS(SELECT 1 FROM {schema}.acknowledgments a WHERE a.consumer_id=%s::uuid AND a.event_id=e.event_id))
                FROM {schema}.snapshots s ORDER BY s.created_at DESC,s.snapshot_id DESC LIMIT 1''').format(schema=schema)
            cursor.execute(snapshot_query, (consumer_id,))
            snapshot = cursor.fetchone()
        if check_ids:
            ack_query = sql.SQL('''SELECT event_id::text FROM {schema}.acknowledgments
                WHERE consumer_id=%s::uuid AND event_id=ANY(%s::uuid[])''').format(schema=schema)
            cursor.execute(ack_query, (consumer_id, check_ids))
            confirmed = [row[0] for row in cursor.fetchall()]
        else:
            confirmed = []
    return {
        'events': [
            {
                'event_id': row[0], 'document_key': row[1], 'revision': row[2], 'operation': row[3],
                'title': row[4], 'content': row[5], 'title_bytes': row[6], 'content_bytes': row[7],
                'is_snapshot': row[8], 'snapshot_id': row[9], 'created_at': row[10].isoformat(),
            }
            for row in rows
        ],
        'snapshot': {'id': snapshot[0], 'rows': snapshot[1], 'events': snapshot[2], 'pending': snapshot[3]} if snapshot else None,
        'confirmed_acks': confirmed,
    }


def _ack(conn, endpoint, consumer_id, event_ids):
    from psycopg2 import sql
    if len(event_ids) > MAX_BATCH:
        raise ValueError('cdc_ack_batch_limit')
    if not event_ids:
        return {'acknowledged': 0}
    # Single batched unnest INSERT replaces N+1 per-event acknowledgment round-trips.
    query = sql.SQL('''INSERT INTO {schema}.acknowledgments(consumer_id,event_id)
        SELECT %s::uuid, unnest(%s::uuid[])
        ON CONFLICT(consumer_id,event_id) DO NOTHING''').format(schema=sql.Identifier(endpoint['schema']))
    with conn.cursor() as cursor:
        cursor.execute(query, (consumer_id, list(event_ids)))
    conn.commit()
    return {'acknowledged': len(event_ids)}


def _dispatch(conn, request):
    endpoint = request['endpoint']; consumer = request['consumer_id']
    if request['operation'] == 'read':
        return _read(
            conn, endpoint, consumer,
            request.get('exclude', []),
            request.get('check_ids', []),
            skip_snapshot_counts=bool(request.get('skip_snapshot_counts', False)),
        )
    return _ack(conn, endpoint, consumer, request['event_ids'])


def main(request):
    endpoint = request['endpoint']; credentials = request['credentials']
    if not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', endpoint['schema']):
        raise ValueError('cdc_schema_invalid')
    if request['operation'] not in {'read', 'ack'}:
        raise ValueError('cdc_operation_invalid')
    with _connection(endpoint, credentials) as conn:
        return _dispatch(conn, request)


def _categorize_error(error: Exception) -> str:
    code = str(getattr(error, 'pgcode', '') or '')
    message = str(error).casefold()
    return (
        str(error) if isinstance(error, ValueError) and str(error).startswith('cdc_')
        else 'cdc_authentication_rejected' if code.startswith('28') or 'password authentication failed' in message or 'no pg_hba.conf entry' in message
        else 'cdc_source_permission_denied' if code == '42501'
        else 'cdc_source_schema_missing' if code in {'42P01', '3F000', '42703'}
        else 'cdc_source_busy' if code in {'53300', '55P03', '40001', '40P01', '57P03'}
        else 'cdc_source_timeout' if code == '57014' or 'timeout expired' in message
        else 'cdc_libpq_capability_unavailable' if 'sslcertmode' in message and 'invalid connection option' in message
        else 'cdc_tls_validation_failed' if 'certificate' in message or 'ssl error' in message
        else 'cdc_source_connection_or_query_failed'
    )


def _serve() -> None:
    cached_key = None
    cached_conn = None
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
                endpoint = request['endpoint']; credentials = request['credentials']
                if not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', endpoint['schema']):
                    raise ValueError('cdc_schema_invalid')
                if request['operation'] not in {'read', 'ack'}:
                    raise ValueError('cdc_operation_invalid')
                conn_key = (
                    endpoint['host'], endpoint['port'], endpoint['database'],
                    endpoint['ca_path'], tuple(endpoint['allowed_networks']),
                    credentials['username'], credentials['password'],
                )
                if cached_conn is None or cached_conn.closed or cached_key != conn_key:
                    if cached_conn is not None and not cached_conn.closed:
                        try:
                            cached_conn.close()
                        except Exception:
                            pass
                    cached_conn = _connection(endpoint, credentials)
                    cached_key = conn_key
                result = _dispatch(cached_conn, request)
                sys.stdout.write(json.dumps({'ok': True, 'result': result}, ensure_ascii=True) + '\n')
                sys.stdout.flush()
            except Exception as error:
                if cached_conn is not None:
                    try:
                        if not cached_conn.closed:
                            cached_conn.rollback()
                    except Exception:
                        try:
                            cached_conn.close()
                        except Exception:
                            pass
                        cached_conn = None
                        cached_key = None
                sys.stdout.write(json.dumps({'ok': False, 'error': _categorize_error(error)}, ensure_ascii=True) + '\n')
                sys.stdout.flush()
    finally:
        if cached_conn is not None and not cached_conn.closed:
            try:
                cached_conn.close()
            except Exception:
                pass


if __name__ == '__main__':
    # Do not copy provider errors or credentials to stdout/stderr.
    if len(sys.argv) >= 2 and sys.argv[1] == '--serve':
        _serve()
    else:
        try:
            request = json.load(sys.stdin)
            result = main(request)
            print(json.dumps({'ok': True, 'result': result}, ensure_ascii=True))
        except Exception as error:
            print(json.dumps({'ok': False, 'error': _categorize_error(error)}, ensure_ascii=True))
            sys.exit(1)
