"""One place that imports every ORM model module.

Why this exists — the failure it prevents is nasty and was found in testing:

Relationships between modules are declared by class *name*, e.g. ``User`` has
``relationship("Grievance", foreign_keys="Grievance.reporter_id")``. SQLAlchemy
resolves those names lazily, when it configures mappers — which happens on the
**first query**, not at import time. If nothing has imported
``app.modules.grievances.models``, the registry has never heard of ``Grievance``,
and that first query fails with::

    InvalidRequestError: ... expression 'Grievance.reporter_id' failed to locate
    a name ("name 'Grievance' is not defined")

The result is a 500 on a perfectly valid request, in the first process that did
not happen to import something unrelated first. A test suite that imports all
models at collection time cannot reproduce it, because every mapper is already
registered by then.

Calling ``load_all_models()`` from ``create_app`` and from ``alembic/env.py``
closes that gap: both startup paths now guarantee the whole registry exists, and
adding a feature module means editing this file once instead of remembering a
step in two places.
"""

from __future__ import annotations


def load_all_models() -> None:
    """Import every model module for its side effect of registering classes.

    The imports are local on purpose: calling this function *is* the action, and
    keeping them inside makes clear that these names are never used. Python caches
    modules, so repeated calls cost a dictionary lookup.
    """
    from app.modules.departments import models as department_models  # noqa: F401
    from app.modules.grievances import models as grievance_models  # noqa: F401
    from app.modules.users import models as user_models  # noqa: F401
