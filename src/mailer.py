# src/mailer.py
from email.message import EmailMessage
import smtplib
import html

def money(x):
    if x is None: 
        return "—"
    # handles strings like "199.99" or Decimals
    return f"{float(x):,.2f} USD"

def render_order_email(p: dict) -> str:
    """
    Expects payload shape:
      {
        "orderNumber": str,
        "orderStatus": str,
        "orderTotal": "752.01",
        "subtotal": "706.68",
        "tax": "35.33",
        "shipping": "10.00",
        "customer": {"email": "...", "name": "..."},
        "items": [
          {"productName":"Prod1","sku":"SKU0001","quantity":1,"unitPrice":"706.68","lineTotal":"706.68"}
        ]
      }
    """
    order_no = p.get("orderNumber") or "N/A"
    customer = p.get("customer") or {}
    cust_name = html.escape(customer.get("name") or "Customer")
    status = html.escape(p.get("orderStatus") or "CONFIRMED")

    rows = []
    for it in p.get("items", []):
        rows.append(f"""
          <tr>
            <td style="padding:6px 8px;border-bottom:1px solid #eee;">{html.escape(it.get('productName',''))}<br>
              <small style="color:#666;">SKU: {html.escape(it.get('sku',''))}</small>
            </td>
            <td style="padding:6px 8px;text-align:center;border-bottom:1px solid #eee;">{it.get('quantity',1)}</td>
            <td style="padding:6px 8px;text-align:right;border-bottom:1px solid #eee;">{money(it.get('unitPrice'))}</td>
            <td style="padding:6px 8px;text-align:right;border-bottom:1px solid #eee;"><strong>{money(it.get('lineTotal'))}</strong></td>
          </tr>
        """)

    items_html = "\n".join(rows) or """
      <tr><td colspan="4" style="padding:8px;color:#666;">No items.</td></tr>
    """

    subtotal = money(p.get("subtotal"))
    tax      = money(p.get("tax"))
    shipping = money(p.get("shipping"))
    total    = money(p.get("orderTotal"))

    return f"""
    <div style="font-family:Segoe UI,Roboto,Arial,sans-serif;max-width:640px;margin:0 auto;color:#111;">
      <h2 style="margin:0 0 12px;">Order <span style="color:#1f7aec;">{html.escape(order_no)}</span> {html.escape(status).lower()}</h2>
      <p style="margin:0 0 16px;">Hi {cust_name},<br>
      Your order <strong>{html.escape(order_no)}</strong> has been <strong>{html.escape(status).lower()}</strong>. Below are the details:</p>

      <table role="presentation" width="100%" style="border-collapse:collapse;border:1px solid #eee;">
        <thead>
          <tr style="background:#f8f9fb;">
            <th align="left"  style="padding:8px;">Item</th>
            <th align="center" style="padding:8px;">Qty</th>
            <th align="right" style="padding:8px;">Unit</th>
            <th align="right" style="padding:8px;">Total</th>
          </tr>
        </thead>
        <tbody>
          {items_html}
        </tbody>
      </table>

      <table role="presentation" width="100%" style="border-collapse:collapse;margin-top:12px;">
        <tr>
          <td></td>
          <td style="width:220px;">
            <table role="presentation" width="100%" style="border-collapse:collapse;">
              <tr><td style="padding:4px 8px;color:#555;">Subtotal</td><td style="padding:4px 8px;text-align:right;">{subtotal}</td></tr>
              <tr><td style="padding:4px 8px;color:#555;">Tax</td><td style="padding:4px 8px;text-align:right;">{tax}</td></tr>
              <tr><td style="padding:4px 8px;color:#555;">Shipping</td><td style="padding:4px 8px;text-align:right;">{shipping}</td></tr>
              <tr><td style="padding:6px 8px;border-top:1px solid #eee;"><strong>Order Total</strong></td>
                  <td style="padding:6px 8px;text-align:right;border-top:1px solid #eee;"><strong>{total}</strong></td></tr>
            </table>
          </td>
        </tr>
      </table>

      <p style="margin-top:16px;color:#666;">If you have questions, just reply to this email.</p>
      <p style="color:#9aa4b2;font-size:12px;">© ECI</p>
    </div>
    """

def send_email(host, port, from_addr, to_addr, subject, html_body):
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content("HTML mail. Please view in an HTML-capable client.")
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP(host, port, timeout=5) as s:
        s.send_message(msg)
