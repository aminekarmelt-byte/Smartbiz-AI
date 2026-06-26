import uuid
from datetime import date
from io import BytesIO

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.permissions import AllowAny

from accounts.models import User
from core.permissions import IsCashier, IsCashierOrManager, IsCompanyMember, IsManager
from core.viewsets import TenantModelViewSet
from crm.models import Customer
from operations.models import Notification

from .models import (
    CashClosure,
    Expense,
    Invoice,
    InvoiceItem,
    Order,
    Payment,
    PaymentPushRequest,
    Product,
    Quotation,
    StockMovement,
)
from .serializers import (
    CashClosureSerializer,
    CheckoutSerializer,
    ExpenseSerializer,
    InitiatePushSerializer,
    InvoiceSerializer,
    OrderSerializer,
    PaymentPushRequestSerializer,
    PaymentSerializer,
    ProductSerializer,
    QuotationSerializer,
    StockMovementSerializer,
)
from .services import apply_payment, prepare_order_for_payment
from .payment_providers import PaymentProviderError, create_mobile_payment


def ariary(value):
    return f"{int(value):,}".replace(',', ' ') + ' Ar'


def _invoice_number(company):
    sequence = Invoice.objects.filter(company=company).count() + 1
    number = f'FAC-{date.today().year}-{sequence:06d}'
    while Invoice.objects.filter(company=company, number=number).exists():
        sequence += 1
        number = f'FAC-{date.today().year}-{sequence:06d}'
    return number


class ProductViewSet(TenantModelViewSet):
    queryset = Product.objects.all()
    serializer_class = ProductSerializer
    search_fields = ['sku', 'barcode', 'name', 'brand', 'category']
    ordering_fields = ['name', 'stock', 'sale_price', 'created_at']
    permission_classes = [IsCompanyMember]

    def get_queryset(self):
        queryset = super().get_queryset()
        include_inactive = self.request.query_params.get('include_inactive') == '1'
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        return queryset

    def _require_manager(self):
        role = str(getattr(self.request.user, 'role', '') or '').upper()
        if not self.request.user.is_superuser and role != 'MANAGER':
            raise PermissionDenied('Seul le manager peut gérer le catalogue des produits.')

    def perform_create(self, serializer):
        self._require_manager()
        serializer.save(company=self.request.user.company)

    def perform_update(self, serializer):
        self._require_manager()
        serializer.save()

    def perform_destroy(self, instance):
        """Soft-delete products so old invoices and orders stay valid."""
        self._require_manager()
        instance.is_active = False
        instance.save(update_fields=['is_active', 'updated_at'])


class StockMovementViewSet(TenantModelViewSet):
    queryset = StockMovement.objects.select_related('product').all()
    serializer_class = StockMovementSerializer
    permission_classes = [IsManager]
    http_method_names = ['get', 'head', 'options']


class QuotationViewSet(TenantModelViewSet):
    queryset = Quotation.objects.prefetch_related('items').select_related('customer').all()
    serializer_class = QuotationSerializer
    search_fields = ['number', 'customer__first_name', 'customer__last_name']
    ordering_fields = ['created_at', 'total', 'valid_until']


class InvoiceViewSet(TenantModelViewSet):
    queryset = Invoice.objects.prefetch_related('items', 'payments').select_related(
        'customer', 'company'
    ).all()
    serializer_class = InvoiceSerializer
    search_fields = ['number', 'customer__first_name', 'customer__last_name', 'customer__business_name']
    ordering_fields = ['issue_date', 'due_date', 'total', 'created_at']
    http_method_names = ['get', 'head', 'options']

    @action(detail=True, methods=['get'])
    def pdf(self, request, pk=None):
        invoice = self.get_object()
        stream = BytesIO()
        pdf = canvas.Canvas(stream, pagesize=A4)
        width, height = A4
        pdf.setFont('Helvetica-Bold', 18)
        pdf.drawString(20 * mm, height - 25 * mm, invoice.company.name)
        pdf.setFont('Helvetica-Bold', 15)
        pdf.drawRightString(width - 20 * mm, height - 25 * mm, f'FACTURE {invoice.number}')
        pdf.setFont('Helvetica', 10)
        pdf.drawString(20 * mm, height - 36 * mm, f'Client : {invoice.customer.display_name}')
        pdf.drawString(20 * mm, height - 42 * mm, f'Date : {invoice.issue_date.strftime("%d/%m/%Y")}')
        pdf.drawString(20 * mm, height - 48 * mm, 'Devise : Ariary malagasy (MGA)')
        y = height - 65 * mm
        pdf.setFont('Helvetica-Bold', 10)
        pdf.drawString(20 * mm, y, 'Description')
        pdf.drawRightString(130 * mm, y, 'Qté')
        pdf.drawRightString(165 * mm, y, 'Prix')
        pdf.drawRightString(195 * mm, y, 'Total')
        y -= 7 * mm
        pdf.setFont('Helvetica', 9)
        for item in invoice.items.all():
            pdf.drawString(20 * mm, y, item.description[:45])
            pdf.drawRightString(130 * mm, y, str(item.quantity))
            pdf.drawRightString(165 * mm, y, ariary(item.unit_price))
            pdf.drawRightString(195 * mm, y, ariary(item.line_total))
            y -= 7 * mm
        y -= 5 * mm
        pdf.setFont('Helvetica-Bold', 11)
        pdf.drawRightString(195 * mm, y, f'Total : {ariary(invoice.total)}')
        y -= 7 * mm
        pdf.drawRightString(195 * mm, y, f'Payé : {ariary(invoice.amount_paid)}')
        y -= 7 * mm
        pdf.drawRightString(195 * mm, y, f'Reste : {ariary(invoice.balance)}')
        pdf.setFont('Helvetica', 8)
        pdf.drawString(20 * mm, 15 * mm, 'Document généré par SmartBiz AI Commerce')
        pdf.save()
        stream.seek(0)
        response = HttpResponse(stream.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{invoice.number}.pdf"'
        return response


class OrderViewSet(TenantModelViewSet):
    queryset = Order.objects.select_related(
        'customer', 'agent', 'cashier', 'invoice', 'company', 'source_conversation'
    ).prefetch_related('items', 'items__product', 'invoice__payments', 'push_requests')
    serializer_class = OrderSerializer
    search_fields = ['number', 'customer__first_name', 'customer__last_name', 'customer__phone']
    ordering_fields = ['created_at', 'total', 'status']
    filterset_fields = ['status', 'channel', 'agent']

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if user.role == 'AGENT':
            return queryset.filter(agent=user)
        if user.role == 'DELIVERY':
            return queryset.none()
        if user.role == 'CASHIER':
            return queryset.filter(
                status__in=[
                    Order.Status.AWAITING_PAYMENT,
                    Order.Status.PUSH_PENDING,
                    Order.Status.PARTIAL,
                    Order.Status.PAID,
                ]
            )
        return queryset

    def perform_create(self, serializer):
        if self.request.user.role != 'AGENT' and not self.request.user.is_superuser:
            raise PermissionDenied('Seul l’agent commercial peut créer une commande.')
        serializer.save()

    def perform_update(self, serializer):
        if self.request.user.role != 'AGENT' and not self.request.user.is_superuser:
            raise PermissionDenied('Seul l’agent commercial peut modifier une commande brouillon.')
        serializer.save()

    @action(detail=True, methods=['post'], url_path='send-to-cashier')
    def send_to_cashier(self, request, pk=None):
        if request.user.role != 'AGENT' and not request.user.is_superuser:
            raise PermissionDenied('Action réservée à l’agent commercial.')
        order = self.get_object()
        if order.agent_id != request.user.id and not request.user.is_superuser:
            raise PermissionDenied('Cette commande appartient à un autre agent.')
        order = prepare_order_for_payment(order=order, actor=request.user, notify_cashiers=True)
        return Response(OrderSerializer(order, context={'request': request}).data)

    @action(detail=True, methods=['post'], permission_classes=[IsCashier])
    def checkout(self, request, pk=None):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        method = serializer.validated_data['method']
        if method in {'MVOLA', 'ORANGE_MONEY', 'AIRTEL_MONEY'}:
            raise ValidationError('Utilisez le paiement Push pour Mobile Money.')
        order = apply_payment(
            order=self.get_object(),
            amount=serializer.validated_data['amount'],
            method=method,
            reference=serializer.validated_data.get('reference', ''),
            cashier=request.user,
        )
        return Response(OrderSerializer(order, context={'request': request}).data)

    @action(detail=True, methods=['post'], permission_classes=[IsCashier], url_path='initiate-push')
    def initiate_push(self, request, pk=None):
        serializer = InitiatePushSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            order = Order.objects.select_for_update().select_related('invoice').get(
                pk=self.get_object().pk
            )
            if order.status not in {Order.Status.AWAITING_PAYMENT, Order.Status.PARTIAL}:
                raise ValidationError('Cette commande n’est pas disponible pour un paiement Push.')
            if not order.invoice_id:
                raise ValidationError('Aucune facture liée à cette commande.')
            amount = serializer.validated_data['amount']
            if amount > order.invoice.balance:
                raise ValidationError('Le montant dépasse le reste à payer.')
            external_reference = f'PUSH-{uuid.uuid4().hex[:12].upper()}'
            try:
                provider_result = create_mobile_payment(
                    order=order,
                    provider=serializer.validated_data['provider'],
                    phone=serializer.validated_data['phone'],
                    amount=amount,
                    reference=external_reference,
                )
            except PaymentProviderError as exc:
                raise ValidationError(str(exc)) from exc
            push = PaymentPushRequest.objects.create(
                company=order.company,
                order=order,
                provider=serializer.validated_data['provider'],
                phone=serializer.validated_data['phone'],
                amount=amount,
                external_reference=external_reference,
                notification_token=provider_result.get('notificationToken', ''),
                payment_link=provider_result.get('paymentLink', ''),
                requested_by=request.user,
                provider_payload=provider_result,
            )
            order.status = Order.Status.PUSH_PENDING
            order.save(update_fields=['status', 'updated_at'])
        return Response(
            {
                'push': PaymentPushRequestSerializer(push).data,
                'order': OrderSerializer(order, context={'request': request}).data,
                'demo_mode': provider_result.get('mode') == 'demo',
                'payment_link': push.payment_link,
                'message': 'Demande créée. Le code secret reste uniquement dans l’interface de l’opérateur.',
            },
            status=201,
        )

    @action(detail=True, methods=['post'], permission_classes=[IsCashier], url_path='confirm-push')
    def confirm_push(self, request, pk=None):
        """Simule le webhook d'approbation du fournisseur en environnement de démonstration."""
        if (
            getattr(settings, 'PAYMENT_PUSH_MODE', 'demo') != 'demo'
            or str(getattr(settings, 'PAYMENT_PROVIDER', 'demo')).lower() != 'demo'
        ):
            raise PermissionDenied('En production, la confirmation vient uniquement du webhook du prestataire.')
        request_id = request.data.get('request_id')
        push = PaymentPushRequest.objects.filter(
            company=request.user.company,
            order=self.get_object(),
            id=request_id,
            status=PaymentPushRequest.Status.PENDING,
        ).first()
        if not push:
            raise ValidationError('Demande Push introuvable ou déjà traitée.')
        push.status = PaymentPushRequest.Status.APPROVED
        push.confirmed_at = timezone.now()
        push.save(update_fields=['status', 'confirmed_at', 'updated_at'])
        order = apply_payment(
            order=push.order,
            amount=push.amount,
            method=push.provider,
            reference=push.external_reference,
            cashier=request.user,
        )
        return Response(
            {
                'push': PaymentPushRequestSerializer(push).data,
                'order': OrderSerializer(order, context={'request': request}).data,
            }
        )

    @action(detail=True, methods=['post'], permission_classes=[IsCashier], url_path='decline-push')
    def decline_push(self, request, pk=None):
        request_id = request.data.get('request_id')
        push = PaymentPushRequest.objects.filter(
            company=request.user.company,
            order=self.get_object(),
            id=request_id,
            status=PaymentPushRequest.Status.PENDING,
        ).first()
        if not push:
            raise ValidationError('Demande Push introuvable ou déjà traitée.')
        push.status = PaymentPushRequest.Status.DECLINED
        push.save(update_fields=['status', 'updated_at'])
        order = push.order
        order.status = Order.Status.AWAITING_PAYMENT
        order.save(update_fields=['status', 'updated_at'])
        return Response({'push': PaymentPushRequestSerializer(push).data})

    @action(detail=True, methods=['get'])
    def receipt(self, request, pk=None):
        order = self.get_object()
        if order.status not in {Order.Status.PAID, Order.Status.READY, Order.Status.DELIVERED}:
            raise ValidationError('Le reçu est disponible après le paiement complet.')
        stream = BytesIO()
        pdf = canvas.Canvas(stream, pagesize=A4)
        width, height = A4
        pdf.setFont('Helvetica-Bold', 20)
        pdf.drawString(20 * mm, height - 25 * mm, order.company.name)
        pdf.setFont('Helvetica-Bold', 15)
        pdf.drawRightString(width - 20 * mm, height - 25 * mm, 'REÇU DE PAIEMENT')
        pdf.setFont('Helvetica', 10)
        pdf.drawString(20 * mm, height - 37 * mm, f'Reçu : {order.receipt_number}')
        pdf.drawString(20 * mm, height - 43 * mm, f'Commande : {order.number}')
        pdf.drawString(20 * mm, height - 49 * mm, f'Client : {order.customer.display_name if order.customer else "Client sans identité"}')
        pdf.drawString(20 * mm, height - 55 * mm, f'Caissier : {order.cashier.get_full_name() or order.cashier.username}')
        y = height - 72 * mm
        pdf.setFont('Helvetica-Bold', 10)
        pdf.drawString(20 * mm, y, 'Article')
        pdf.drawRightString(140 * mm, y, 'Qté')
        pdf.drawRightString(195 * mm, y, 'Montant')
        y -= 8 * mm
        pdf.setFont('Helvetica', 9)
        for item in order.items.all():
            pdf.drawString(20 * mm, y, item.description[:55])
            pdf.drawRightString(140 * mm, y, str(item.quantity))
            pdf.drawRightString(195 * mm, y, ariary(item.line_total))
            y -= 7 * mm
        y -= 5 * mm
        pdf.setFont('Helvetica-Bold', 13)
        pdf.drawRightString(195 * mm, y, f'TOTAL PAYÉ : {ariary(order.amount_paid)}')
        pdf.setFont('Helvetica', 9)
        pdf.drawString(20 * mm, 20 * mm, 'Merci pour votre achat.')
        pdf.save()
        stream.seek(0)
        response = HttpResponse(stream.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{order.receipt_number}.pdf"'
        return response

    @action(detail=False, methods=['get'], permission_classes=[IsCashier], url_path='cashier-queue')
    def cashier_queue(self, request):
        orders = self.get_queryset().filter(
            status__in=[
                Order.Status.AWAITING_PAYMENT,
                Order.Status.PUSH_PENDING,
                Order.Status.PARTIAL,
            ]
        ).order_by('created_at')
        return Response(OrderSerializer(orders, many=True, context={'request': request}).data)


def _payment_method_from_papi(value, fallback='OTHER'):
    normalized = str(value or fallback or '').upper().replace('-', '_').replace(' ', '_')
    aliases = {'ARTEL_MONEY': 'AIRTEL_MONEY', 'AIRTEL': 'AIRTEL_MONEY', 'ORANGE': 'ORANGE_MONEY'}
    normalized = aliases.get(normalized, normalized)
    allowed = {'MVOLA', 'ORANGE_MONEY', 'AIRTEL_MONEY', 'CARD', 'BANK', 'OTHER'}
    return normalized if normalized in allowed else 'OTHER'


@api_view(['POST'])
@permission_classes([AllowAny])
def papi_payment_webhook(request):
    reference = str(request.data.get('paymentReference', '')).strip()
    token = str(request.data.get('notificationToken', '')).strip()
    status_value = str(request.data.get('paymentStatus', '')).upper()
    currency = str(request.data.get('currency', '')).upper()
    amount = request.data.get('amount')
    if not reference or not token:
        return Response({'detail': 'Notification incomplète.'}, status=400)
    with transaction.atomic():
        push = PaymentPushRequest.objects.select_for_update().select_related(
            'order', 'order__invoice', 'requested_by'
        ).filter(external_reference=reference).first()
        if not push:
            return Response({'detail': 'Référence inconnue.'}, status=404)
        if push.notification_token != token:
            return Response({'detail': 'Jeton de notification invalide.'}, status=403)
        if currency != 'MGA' or int(amount or 0) != int(push.amount):
            return Response({'detail': 'Montant ou devise invalide.'}, status=409)
        if push.status == PaymentPushRequest.Status.APPROVED:
            return Response({'received': True, 'idempotent': True})
        push.provider_payload = request.data
        if status_value == 'SUCCESS':
            push.status = PaymentPushRequest.Status.APPROVED
            push.confirmed_at = timezone.now()
            cashier = push.requested_by
            if not cashier or cashier.role != User.Role.CASHIER:
                cashier = User.objects.filter(
                    company=push.company, role=User.Role.CASHIER, is_active=True
                ).first()
            if not cashier:
                return Response({'detail': 'Aucun caissier actif.'}, status=409)
            order = apply_payment(
                order=push.order,
                amount=push.amount,
                method=_payment_method_from_papi(request.data.get('paymentMethod'), push.provider),
                reference=str(request.data.get('merchantPaymentReference', reference)),
                cashier=cashier,
            )
        elif status_value == 'FAILED':
            push.status = PaymentPushRequest.Status.FAILED
            order = push.order
            order.status = Order.Status.AWAITING_PAYMENT
            order.save(update_fields=['status', 'updated_at'])
        else:
            push.status = PaymentPushRequest.Status.PENDING
        push.save(update_fields=['status', 'confirmed_at', 'provider_payload', 'updated_at'])
    return Response({'received': True})


class PaymentViewSet(TenantModelViewSet):
    queryset = Payment.objects.select_related('invoice').all()
    serializer_class = PaymentSerializer
    permission_classes = [IsCashierOrManager]
    http_method_names = ['get', 'head', 'options']


class PaymentPushRequestViewSet(TenantModelViewSet):
    queryset = PaymentPushRequest.objects.select_related('order', 'requested_by').all()
    serializer_class = PaymentPushRequestSerializer
    permission_classes = [IsCashierOrManager]
    http_method_names = ['get', 'head', 'options']


class CashClosureViewSet(TenantModelViewSet):
    queryset = CashClosure.objects.select_related('cashier').all()
    serializer_class = CashClosureSerializer
    permission_classes = [IsCashier]
    http_method_names = ['get', 'post', 'head', 'options']

    def perform_create(self, serializer):
        today = timezone.localdate()
        if CashClosure.objects.filter(
            company=self.request.user.company,
            cashier=self.request.user,
            closure_date=today,
        ).exists():
            raise ValidationError('La caisse a déjà été clôturée aujourd’hui.')
        payments = Payment.objects.filter(
            company=self.request.user.company,
            paid_at__date=today,
        )
        cash_total = payments.filter(method='CASH').aggregate(value=Sum('amount'))['value'] or 0
        mobile_total = payments.filter(
            method__in=['MVOLA', 'ORANGE_MONEY', 'AIRTEL_MONEY']
        ).aggregate(value=Sum('amount'))['value'] or 0
        bank_total = payments.filter(method__in=['BANK', 'CARD', 'CHEQUE']).aggregate(
            value=Sum('amount')
        )['value'] or 0
        serializer.save(
            company=self.request.user.company,
            cashier=self.request.user,
            closure_date=today,
            theoretical_cash=cash_total,
            mobile_total=mobile_total,
            bank_total=bank_total,
            transaction_count=payments.count(),
        )

    @action(detail=False, methods=['get'], url_path='today')
    def today(self, request):
        closure = self.get_queryset().filter(
            cashier=request.user, closure_date=timezone.localdate()
        ).first()
        return Response(CashClosureSerializer(closure).data if closure else None)


class ExpenseViewSet(TenantModelViewSet):
    queryset = Expense.objects.all()
    serializer_class = ExpenseSerializer
    permission_classes = [IsManager]
