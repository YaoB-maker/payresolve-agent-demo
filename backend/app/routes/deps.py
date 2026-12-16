from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from ..auth import require_any_authenticated, require_roles
from ..db import get_db
from ..models import User


DbSession = Annotated[Session, Depends(get_db)]
AuthUser = Annotated[User, Depends(require_any_authenticated)]

CaseActor = Annotated[User, Depends(require_roles("operator", "risk"))]
ScenarioActor = Annotated[User, Depends(require_roles("operator", "risk", "release"))]
FinanceActor = Annotated[User, Depends(require_roles("operator", "risk"))]
RiskActor = Annotated[User, Depends(require_roles("risk"))]
ReleaseActor = Annotated[User, Depends(require_roles("release"))]
OperationsActor = Annotated[User, Depends(require_roles("operator", "risk", "release"))]
