"""SUNAT access: the validez API client (``token``, ``validez``, ``verdict``) and the
ERP's ``SunatPort`` seam (``port``, ``fake``, ``credits``, ``factory``, ``mk_adapter``).

The package imports neither ``pipeline``, ``queue``, ``api`` nor ``events``: it
depends inward on ``store``, ``secrets`` and ``config`` only.
"""
