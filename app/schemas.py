from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


TxType = Literal[
    "gasto",
    "terceros",
    "pago_tarjeta",
    "pago_anticipado",
    "ingreso",
    "transferencia",
    "ahorro_inversion",
    "traspaso_propio",
]
AccountType = Literal["credit_cmr", "debit_checking", "mercado_pago", "cash"]
AccountFilter = Literal["all", "credit_cmr", "debit_checking", "mercado_pago", "cash"]


class TransactionPatch(BaseModel):
    tx_type: TxType | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    clear_category: bool = False
    clear_subcategory: bool = False
    third_party_name: str | None = None
    cuotas_pendientes: int | None = Field(default=None, ge=0)
    billing_cycle: str | None = None
    notes: str | None = None
    exclude_from_summary: bool | None = None
    save_rule: bool = False
    rule_pattern: str | None = None
    rule_match_type: Literal["contains", "exact", "regex"] = "contains"
    rule_titular_filter: Literal["all", "Titular", "Adicional"] = "all"
    rule_priority: int = 40
    apply_rule_to_existing: bool = True
    propagate_plan: bool = False


class TransactionBulkPatch(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=500)
    tx_type: TxType | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    clear_category: bool = False
    clear_subcategory: bool = False
    third_party_name: str | None = None
    billing_cycle: str | None = None
    exclude_from_summary: bool | None = None


class TransactionBulkDelete(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=500)


class TransactionSplitPart(BaseModel):
    amount: int = Field(..., gt=0)
    description: str = Field(..., min_length=1, max_length=200)
    tx_type: TxType = "gasto"
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    notes: str | None = None


class TransactionSplitRequest(BaseModel):
    parts: list[TransactionSplitPart] = Field(..., min_length=2, max_length=20)


class ManualTransactionCreate(BaseModel):
    purchase_date: str
    description: str
    account_type: AccountType = "credit_cmr"
    credit_card_id: int | None = None
    bank_account_id: int | None = None
    titular_adicional: Literal["Titular", "Adicional"] = "Titular"
    monto: int
    cuotas_pendientes: int = Field(default=0, ge=0)
    valor_cuota: int | None = None
    tx_type: TxType = "gasto"
    is_income: bool | None = None
    billing_cycle: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    notes: str | None = None

    @field_validator("billing_cycle", mode="before")
    @classmethod
    def _normalize_billing_cycle(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value


class CategoryCreate(BaseModel):
    name: str
    color: str = Field(default="#64748b", pattern=r"^#[0-9a-fA-F]{6}$")
    monthly_budget: int = 0


class CategoryPatch(BaseModel):
    name: str | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    monthly_budget: int | None = Field(default=None, ge=0)


class SubcategoryCreate(BaseModel):
    name: str


class RuleCreate(BaseModel):
    pattern: str
    match_type: Literal["contains", "exact", "regex"] = "contains"
    titular_filter: Literal["all", "Titular", "Adicional"] = "all"
    tx_type: TxType = "gasto"
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    min_amount: int | None = Field(default=None, ge=0)
    max_amount: int | None = Field(default=None, ge=0)
    priority: int = 30
    exclude_from_summary: bool = False
    apply_now: bool = True


class RulePatch(BaseModel):
    pattern: str | None = None
    match_type: Literal["contains", "exact", "regex"] | None = None
    titular_filter: Literal["all", "Titular", "Adicional"] | None = None
    tx_type: TxType | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    clear_category: bool = False
    clear_subcategory: bool = False
    third_party_name: str | None = None
    min_amount: int | None = Field(default=None, ge=0)
    max_amount: int | None = Field(default=None, ge=0)
    clear_amount_range: bool = False
    priority: int | None = None
    exclude_from_summary: bool | None = None


class SettingsPatch(BaseModel):
    cmr_credit_limit: int | None = Field(default=None, ge=0)
    initial_balance_mercado_pago: int | None = None
    initial_balance_cash: int | None = None
    investment_balance_fintual: int | None = Field(default=None, ge=0)
    emergency_fund_target_months: int | None = Field(default=None, ge=1, le=24)


class FixedExpenseCreate(BaseModel):
    name: str
    amount: int = Field(ge=0)
    entry_type: Literal["expense", "income", "variable"] = "expense"
    is_active: bool = True
    active_months: str | None = None
    notes: str | None = None


class FixedExpensePatch(BaseModel):
    name: str | None = None
    amount: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    active_months: str | None = None
    notes: str | None = None


class CreditCardCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    bank: str = Field(default="Falabella", min_length=1, max_length=50)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    credit_limit: int = Field(default=0, ge=0)
    billing_day: int | None = Field(default=None, ge=1, le=31)
    due_day: int | None = Field(default=None, ge=1, le=31)
    color: str = Field(default="#ef4444", pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int = Field(default=1, ge=0, le=1)


class CreditCardUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    bank: str | None = Field(default=None, min_length=1, max_length=50)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    credit_limit: int | None = Field(default=None, ge=0)
    billing_day: int | None = Field(default=None, ge=1, le=31)
    due_day: int | None = Field(default=None, ge=1, le=31)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int | None = Field(default=None, ge=0, le=1)


BankAccountType = Literal["checking", "vista", "savings"]


class BankAccountCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    bank: str = Field(default="Falabella", min_length=1, max_length=50)
    account_type: BankAccountType = "checking"
    account_number: str | None = Field(default=None, max_length=64)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    initial_balance: int = 0
    color: str = Field(default="#0f766e", pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int = Field(default=1, ge=0, le=1)

    @field_validator("last4", "account_number", mode="before")
    @classmethod
    def _empty_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v


class BankAccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    bank: str | None = Field(default=None, min_length=1, max_length=50)
    account_type: BankAccountType | None = None
    account_number: str | None = Field(default=None, max_length=64)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    initial_balance: int | None = None
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: int | None = Field(default=None, ge=0, le=1)

    @field_validator("last4", "account_number", mode="before")
    @classmethod
    def _empty_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v


class PendingItemCreate(BaseModel):
    month: str
    name: str
    amount: int = Field(ge=0)
    direction: Literal["payable", "receivable"] = "payable"
    notes: str | None = None


class PendingItemPatch(BaseModel):
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    name: str | None = None
    amount: int | None = Field(default=None, ge=0)
    is_done: bool | None = None
    settled_month: str | None = None
    notes: str | None = None


class PartnerIncomeSet(BaseModel):
    amount: int = Field(ge=0)


class MonthlyBudgetSet(BaseModel):
    budget: int = Field(ge=0)


class AuthRegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(..., min_length=10, max_length=128)
    display_name: str | None = Field(default=None, max_length=80)

    @field_validator("email", mode="before")
    @classmethod
    def _strip_email(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class AuthLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class AuthChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=10, max_length=128)


class AuthUserOut(BaseModel):
    id: str
    email: str
    display_name: str | None = None


class UploadDownloadUrlOut(BaseModel):
    upload_id: int
    filename: str
    url: str
    expires_in: int


class ReceiptOut(BaseModel):
    id: int
    transaction_id: int | None = None
    filename: str
    content_type: str
    file_size_bytes: int
    file_sha256: str
    storage_key: str
    notes: str | None = None
    uploaded_at: str


class ReceiptDownloadUrlOut(BaseModel):
    receipt_id: int
    filename: str
    content_type: str
    url: str
    expires_in: int


PlanCode = Literal["pro_monthly", "pro_yearly"]


class BillingPlanOut(BaseModel):
    code: PlanCode
    name: str
    interval: Literal["month", "year"]
    configured: bool
    amount: int | None = None
    currency: str = "CLP"
    display_price: str | None = None
    savings_pct: int | None = None


class BillingConfigOut(BaseModel):
    billing_enabled: bool
    trial_days: int = 0
    plans: list[BillingPlanOut]
    entitlements: list[dict] = Field(default_factory=list)


class BillingSubscriptionOut(BaseModel):
    plan_code: str
    status: str
    current_period_start: str | None = None
    current_period_end: str | None = None
    cancel_at_period_end: bool = False
    canceled_at: str | None = None
    trial_end: str | None = None


class BillingStatusOut(BaseModel):
    billing_enabled: bool
    tier: Literal["free", "pro"]
    is_pro: bool
    can_manage_billing: bool
    subscription: BillingSubscriptionOut | None = None
    entitlements: dict = Field(default_factory=dict)


class BillingCheckoutRequest(BaseModel):
    plan_code: PlanCode


class BillingCheckoutResponse(BaseModel):
    checkout_url: str
    session_id: str


class BillingPortalResponse(BaseModel):
    portal_url: str


class AccountPurgeRequest(BaseModel):
    confirmation: str = Field(..., min_length=1, max_length=32)
    password: str | None = Field(default=None, max_length=128)


class AccountPurgeResponse(BaseModel):
    purged: bool = True
    purged_at: str
    backend: Literal["sqlite", "postgres"]
    deleted_counts: dict[str, int]
    backups_removed: int = 0
    stripe_subscriptions_canceled: int = 0
    r2_objects_deleted: int = 0
    r2_objects_failed: int = 0


WorkspaceType = Literal["personal", "household", "business"]
CurrencyCode = Literal["CLP", "USD", "EUR", "PEN", "COP", "MXN", "ARS"]
InitialAccountType = Literal["credit_card", "debit_checking", "mercado_pago", "cash"]


class WorkspacePatch(BaseModel):
    workspace_name: str | None = Field(default=None, min_length=1, max_length=80)
    workspace_type: WorkspaceType | None = None
    default_currency: CurrencyCode | None = None

    @field_validator("workspace_name", mode="before")
    @classmethod
    def _strip_workspace_name(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                raise ValueError("El nombre del espacio no puede estar vacío.")
            return stripped
        return v




class OnboardingInitialAccount(BaseModel):
    account_type: InitialAccountType = "credit_card"
    name: str | None = Field(default=None, max_length=100)
    bank: str | None = Field(default="Falabella", max_length=50)
    last4: str | None = Field(default=None, pattern=r"^\d{4}$")
    credit_limit: int = Field(default=0, ge=0)
    billing_day: int | None = Field(default=None, ge=1, le=31)
    due_day: int | None = Field(default=None, ge=1, le=31)
    color: str = Field(default="#ef4444", pattern=r"^#[0-9a-fA-F]{6}$")
    initial_balance: int = Field(default=0)

    @field_validator("name", "bank", mode="before")
    @classmethod
    def _strip_optional_text(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


class OnboardingCompleteRequest(BaseModel):
    workspace_name: str = Field(..., min_length=1, max_length=80)
    workspace_type: WorkspaceType = "personal"
    default_currency: CurrencyCode = "CLP"
    initial_account: OnboardingInitialAccount

    @field_validator("workspace_name", mode="before")
    @classmethod
    def _strip_workspace_name(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                raise ValueError("El nombre del espacio no puede estar vacío.")
            return stripped
        return v


class UploadCardReassignRequest(BaseModel):
    credit_card_id: int


class UploadBankAccountReassignRequest(BaseModel):
    bank_account_id: int


class UploadTransactionItemOut(BaseModel):
    id: int
    purchase_date: str
    billing_cycle: str
    description_clean: str
    monto: int
    valor_cuota: int
    cuotas_pendientes: int = 0
    tx_type: str
    category_name: str | None = None
    subcategory_name: str | None = None
    categorized_by: str
    exclude_from_summary: int = 0
    credit_card_id: int | None = None
    bank_account_id: int | None = None
    is_manual_edited: bool = False


class UploadDetailOut(BaseModel):
    id: int
    filename: str
    account_type: str
    statement_date: str | None = None
    next_billing_date: str | None = None
    billing_cycle: str | None = None
    card_last4: str | None = None
    account_number: str | None = None
    saldo_disponible: int | None = None
    credit_card_id: int | None = None
    credit_card_name: str | None = None
    credit_card_color: str | None = None
    credit_card_last4: str | None = None
    bank_account_id: int | None = None
    bank_account_name: str | None = None
    bank_account_color: str | None = None
    bank_account_last4: str | None = None
    total_rows: int = 0
    inserted_rows: int = 0
    updated_rows: int = 0
    skipped_rows: int = 0
    uploaded_at: str
    stored_in_r2: bool = False
    linked_transactions_count: int = 0
    manual_edited_count: int = 0
    uncategorized_count: int = 0
    receipts_count: int = 0
    total_monto: int = 0
    total_valor_cuota: int = 0
    min_date: str | None = None
    max_date: str | None = None
    can_reassign_card: bool = False
    can_reassign_bank_account: bool = False
    transactions: list[UploadTransactionItemOut] = Field(default_factory=list)


class UploadCardReassignOut(BaseModel):
    upload_id: int
    previous_credit_card_id: int | None = None
    credit_card_id: int
    credit_card_name: str
    updated_transactions: int


class UploadBankAccountReassignOut(BaseModel):
    upload_id: int
    previous_bank_account_id: int | None = None
    bank_account_id: int
    bank_account_name: str
    updated_transactions: int


class UploadRollbackOut(BaseModel):
    deleted: bool = True
    upload_id: int
    filename: str
    deleted_transactions: int
    detached_receipts: int
    r2_deleted: bool = False


ReconciliationKind = Literal["card_payment", "internal_transfer"]
ReconciliationStatus = Literal["suggested", "confirmed", "rejected"]


class ReconciliationRunRequest(BaseModel):
    month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")


class ReconciliationManualCreate(BaseModel):
    source_tx_id: int = Field(..., ge=1)
    target_tx_id: int = Field(..., ge=1)
    kind: ReconciliationKind


class ReconciliationRunOut(BaseModel):
    auto_confirmed: int
    suggested: int


class NetWorthSnapshotCreate(BaseModel):
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    notes: str | None = Field(default=None, max_length=240)


class WhatIfNewPurchase(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    total_amount: int = Field(..., gt=0)
    installments: int = Field(..., ge=1, le=60)
    start_month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    monthly_interest_rate_pct: float = Field(default=0.0, ge=0.0, le=15.0)
    credit_card_id: int | None = None


class WhatIfPrepayment(BaseModel):
    transaction_id: int = Field(..., ge=1)
    prepay_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    mode: Literal["full", "partial"] = "full"
    extra_amount: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_partial_amount(self) -> WhatIfPrepayment:
        if self.mode == "partial" and self.extra_amount is None:
            raise ValueError("extra_amount es requerido cuando mode='partial'")
        return self


class ProjectionSimulateRequest(BaseModel):
    months_ahead: int = Field(default=12, ge=1, le=36)
    titular: Literal["all", "Titular", "Adicional"] = "all"
    reference_cycle: str | None = None
    scenario: Literal["plan", "history"] = "plan"
    credit_card_id: int | None = None
    new_purchases: list[WhatIfNewPurchase] = Field(default_factory=list, max_length=20)
    prepayments: list[WhatIfPrepayment] = Field(default_factory=list, max_length=20)


AISection = Literal["overview", "credit_cards", "projections", "net_worth", "transactions_summary"]


class AIQueryRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    section: AISection = "overview"
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    account_type: AccountFilter = "all"
    credit_card_id: int | None = Field(default=None, ge=1)
    use_cache: bool = True
    allow_fallback: bool = True


class AIStatusOut(BaseModel):
    available: bool
    binary: str
    resolved_path: str | None = None
    model: str | None = None
    effort: str | None = None
    timeout_seconds: int
    cache: dict[str, int]
    data_fingerprint: str | None = None


class AIQueryResponse(BaseModel):
    ok: bool
    section: AISection
    cached: bool = False
    fallback: bool = False
    model: str | None = None
    cache_key: str
    data_fingerprint: str
    response: str | None = None
    error: str | None = None
    error_code: str | None = None


class DashboardBriefRequest(BaseModel):
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    account_type: AccountFilter = "all"
    titular_adicional: Literal["all", "Titular", "Adicional"] = "all"
    credit_card_id: int | None = Field(default=None, ge=1)
    bank_account_id: int | None = Field(default=None, ge=1)
    force_refresh: bool = False


class DashboardBriefRealVsNoise(BaseModel):
    own_spent: int = 0
    third_party_total: int = 0
    adicional_spent: int = 0
    payments_total: int = 0
    summary_note: str = ""


class DashboardBriefAnomaly(BaseModel):
    description: str
    amount: int
    date: str
    reason: str
    explanation: str


class DashboardBriefPayload(BaseModel):
    headline: str
    findings: list[str] = Field(default_factory=list)
    real_vs_noise: DashboardBriefRealVsNoise
    anomalies: list[DashboardBriefAnomaly] = Field(default_factory=list)


class DashboardBriefResponse(BaseModel):
    headline: str
    findings: list[str] = Field(default_factory=list)
    real_vs_noise: DashboardBriefRealVsNoise
    anomalies: list[DashboardBriefAnomaly] = Field(default_factory=list)
    cached: bool = False
    generated_at: str
    source: Literal["agy", "fallback"]
    fingerprint: str


class AISuggestCategoriesRequest(BaseModel):
    transaction_ids: list[int] | None = Field(default=None, max_length=50)
    month: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    account_type: AccountFilter = "all"
    credit_card_id: int | None = Field(default=None, ge=1)
    bank_account_id: int | None = Field(default=None, ge=1)
    limit: int = Field(default=25, ge=1, le=50)
    force_refresh: bool = False


class AISuggestedRule(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=120)
    match_type: Literal["contains", "exact", "regex"] = "contains"
    titular_filter: Literal["all", "Titular", "Adicional"] = "all"
    priority: int = Field(default=40, ge=1, le=100)
    already_exists: bool = False


class AICategorySuggestionPayloadItem(BaseModel):
    transaction_id: int
    tx_type: TxType = "gasto"
    category_id: int | None = None
    subcategory_id: int | None = None
    third_party_name: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reason: str = ""
    suggested_rule: AISuggestedRule | None = None


class AICategorySuggestionsPayload(BaseModel):
    suggestions: list[AICategorySuggestionPayloadItem] = Field(default_factory=list)


class AICategorySuggestionOut(AICategorySuggestionPayloadItem):
    purchase_date: str
    description_clean: str
    valor_cuota: int
    titular_adicional: str
    account_type: str
    category_name: str | None = None
    subcategory_name: str | None = None


class AISuggestCategoriesResponse(BaseModel):
    suggestions: list[AICategorySuggestionOut] = Field(default_factory=list)
    total_uncategorized: int = 0
    cached: bool = False
    generated_at: str
    source: Literal["agy", "fallback"]
    fingerprint: str





