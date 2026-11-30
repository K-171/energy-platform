"""Public configuration and ingestion contracts. Values retain their physical units."""
from datetime import datetime, date
from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator


DEFAULT_OPERATING_DAYS = (0, 1, 2, 3, 4)
DEFAULT_OPERATING_START = 480
DEFAULT_OPERATING_END = 1110
DEFAULT_CO2_FACTOR = Decimal('0.68')
Weekday = Annotated[int, Field(strict=True, ge=0, le=6)]


class Period(BaseModel):
    code: Literal['HC', 'HPL', 'HP']
    start_minute: int = Field(ge=0, lt=1440)
    end_minute: int = Field(gt=0, le=1440)


class Season(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    start: str = Field(pattern=r'^\d{2}-\d{2}$')
    end: str = Field(pattern=r'^\d{2}-\d{2}$')
    periods: list[Period]

    @model_validator(mode='after')
    def complete_schedule(self):
        date.fromisoformat('2024-' + self.start)
        date.fromisoformat('2024-' + self.end)
        slots = sorted(self.periods, key=lambda p: p.start_minute)
        cursor = 0
        for p in slots:
            if p.start_minute != cursor or p.end_minute <= p.start_minute:
                raise ValueError('Les plages doivent couvrir les 24 h sans chevauchement.')
            cursor = p.end_minute
        if cursor != 1440:
            raise ValueError('Chaque saison doit couvrir les 24 h.')
        return self


class Tariff(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    effective_at: datetime
    provider: str = Field(default='Fournisseur à confirmer', min_length=1, max_length=150)
    contract: str = Field(default='Contrat ENSAM à renseigner', min_length=1, max_length=150)
    source: str = Field(min_length=5, max_length=1000)
    synthetic: bool = True
    rates: dict[str, Decimal]
    prices_include_vat: bool = False
    vat_rate: Decimal = Field(default=Decimal('0'), ge=0, le=1)
    fixed_monthly: Decimal = Field(default=Decimal('0'), ge=0, le=1000000)
    fixed_allocation: str = Field(default='Aucune charge partagée imputée', max_length=500)
    subscribed_kva: Decimal | None = Field(default=None, gt=0, le=100000)
    annual_kva_premium: Decimal | None = Field(default=None, ge=0, le=100000)
    exceedance_method: Literal['disabled', 'course'] = 'disabled'
    pf_method: Literal['disabled', 'course'] = 'disabled'
    pf_threshold: Decimal = Field(default=Decimal('0.9'), gt=0, le=1)
    operating_days: list[Weekday] = Field(default_factory=lambda: list(DEFAULT_OPERATING_DAYS), min_length=1, max_length=7)
    operating_start_minute: int = Field(default=DEFAULT_OPERATING_START, strict=True, ge=0, lt=1440)
    operating_end_minute: int = Field(default=DEFAULT_OPERATING_END, strict=True, gt=0, le=1440)
    co2_kg_per_kwh: Decimal = Field(default=DEFAULT_CO2_FACTOR, ge=0)
    seasons: list[Season] = Field(min_length=1, max_length=12)

    @field_validator('effective_at')
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError('Un décalage UTC explicite est obligatoire.')
        return value

    @field_validator('rates')
    @classmethod
    def rates_valid(cls, value):
        if set(value) != {'HC', 'HPL', 'HP'}:
            raise ValueError('Les trois tarifs HC, HPL et HP sont obligatoires.')
        if any(not x.is_finite() or x < 0 or x > 1000 for x in value.values()):
            raise ValueError('Tarif hors limites.')
        return value

    @model_validator(mode='after')
    def valid_year(self):
        if len(set(self.operating_days)) != len(self.operating_days):
            raise ValueError('Les jours d’activité doivent être uniques.')
        if self.operating_start_minute >= self.operating_end_minute:
            raise ValueError('L’heure de fin d’activité doit suivre l’heure de début.')
        d = date(2024, 1, 1)
        from datetime import timedelta
        while d.year == 2024:
            md = d.strftime('%m-%d')
            matches = [s for s in self.seasons if (s.start <= md <= s.end if s.start <= s.end else md >= s.start or md <= s.end)]
            if len(matches) != 1:
                raise ValueError('Les saisons doivent couvrir toute l’année sans chevauchement.')
            d += timedelta(days=1)
        if not self.synthetic and ('confirmer' in self.provider.lower() or 'renseigner' in self.contract.lower()):
            raise ValueError('Renseignez le fournisseur et le contrat avant de quitter la simulation.')
        if (self.annual_kva_premium is None) != (self.subscribed_kva is None):
            raise ValueError('Puissance souscrite et prime annuelle doivent être renseignées ensemble.')
        if self.exceedance_method == 'course' and self.subscribed_kva is None:
            raise ValueError('La formule de dépassement nécessite une puissance souscrite.')
        if (self.fixed_monthly>0 or self.subscribed_kva is not None) and self.fixed_allocation.startswith('Aucune'):
            raise ValueError('Précisez la politique d’imputation départementale des charges fixes.')
        return self


class Snapshot(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal[1]
    department: Literal['forge_foundry']
    source: dict
    timestamp: datetime
    quality: Literal['ok', 'partial', 'incomplete']
    missing_required_blocks: list[str]
    unavailable_measurements: list[str]
    measurements: dict[str, float | str | None]
    block_status: dict[str, dict]

    @field_validator('timestamp')
    @classmethod
    def require_utc_offset(cls, v):
        if v.tzinfo is None:
            raise ValueError('Timestamp sans fuseau horaire.')
        return v


class ShiftRequest(BaseModel):
    energy_kwh: Decimal = Field(ge=0, le=1000000)
    from_period: Literal['HC', 'HPL', 'HP'] = 'HP'
    to_period: Literal['HC', 'HPL', 'HP'] = 'HC'


class ComparisonRequest(BaseModel):
    baseline_kwh: Decimal = Field(gt=0)
    after_kwh: Decimal = Field(ge=0)
    equivalent_conditions: bool = False
    baseline_production: Decimal | None = Field(default=None, gt=0)
    after_production: Decimal | None = Field(default=None, gt=0)


class CompensationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    p_kw: float = Field(ge=0, le=100000)
    initial_pf: float = Field(gt=0, le=1)
    target_pf: float = Field(default=0.92, gt=0, le=1)
    capex_mad_per_kvar: Decimal | None = Field(default=None, ge=0)
    annual_savings_mad: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def valid_target(self):
        if self.target_pf < self.initial_pf:
            raise ValueError('Le facteur de puissance cible doit atteindre au moins la valeur initiale.')
        return self


class SubscribedPowerRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    peak_kva: Decimal = Field(gt=0, le=100000)
    annual_kva_premium: Decimal | None = Field(default=None, ge=0, le=100000)


class ActivityRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    activity_date: date
    label: str = Field(min_length=1, max_length=150)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=40)
