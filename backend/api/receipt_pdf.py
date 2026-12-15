"""GET /api/pay/{token}/receipt.pdf: the customer's receipt as a file their
phone or computer saves (services/receipt_pdf.py). Public like the receipt
page: the token is the key. Only for a paid bill."""
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

router = APIRouter()


@router.get("/pay/{token}/receipt.pdf")
def receipt_pdf(token: str):
    from api.stripe_pay import pay_info
    from services import receipt_pdf as rp
    info = pay_info(token, preview=1)
    if info.get("status") != "paid":
        raise HTTPException(status_code=404, detail="This receipt isn't ready yet.")
    return Response(content=rp.build(info), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{rp.filename(info)}"', "Cache-Control": "private, no-store"})
