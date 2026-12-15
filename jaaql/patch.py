def monkey_patch():
    from gevent import monkey
    monkey.patch_all()

    import requests_unixsocket
    requests_unixsocket.monkeypatch()

    # A process of JAAQL's own that calls gunicorn's socket says it is the box, as nginx does for the box's own tools (jaaql/mvc/box_peer.py)
    from requests_unixsocket.adapters import UnixAdapter
    from jaaql.mvc.box_peer import send_the_box_verdict
    send_the_box_verdict(UnixAdapter)
