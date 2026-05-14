from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import os
from dotenv import load_dotenv
from supabase import create_client, Client
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone, timedelta, time
import asyncio
import httpx
from contextlib import asynccontextmanager
from fastapi.responses import UJSONResponse
try:
    import razorpay
except ImportError:
    razorpay = None

# Load environment variables
load_dotenv()

# Supabase initialization
url = os.environ.get("SUPABASE_URL")
key = os.environ.get("SUPABASE_KEY")
supabase: Client = create_client(url, key) if url and key else None

# Razorpay initialization
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET")
razorpay_client = None
if razorpay and RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET:
    try:
        razorpay_client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))
    except Exception as e:
        print(f"RAZORPAY INIT ERROR: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup logic (optional keep-alive)
    yield

app = FastAPI(
    title="Multi Poll Cafe API",
    lifespan=lifespan,
    default_response_class=UJSONResponse
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Models ---
class LoginRequest(BaseModel):
    username: str
    password: str

@app.post("/api/login")
async def login(req: LoginRequest):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    
    print(f"LOGIN ATTEMPT: Username='{req.username}'")
    
    try:
        response = supabase.table("cafes").select("*").eq("username", req.username).eq("password", req.password).execute()
        
        print(f"MATCHING CAFES FOUND: {len(response.data)}")
        
        if response.data and len(response.data) > 0:
            return {"status": "success", "user_type": "cafe_admin", "user": response.data[0]}
        else:
            raise HTTPException(status_code=401, detail="Invalid cafe credentials")
    except Exception as e:
        print(f"LOGIN ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/settle-test")
async def settle_test():
    return {"status": "ok", "message": "Settlement routes are active"}

@app.post("/api/settle/{cafe_id}")
async def perform_settlement(cafe_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        success = await run_settlement_logic(cafe_id)
        if success:
            return {"message": "Month settled successfully"}
        else:
            raise HTTPException(status_code=500, detail="Failed to save settlement record")
    except HTTPException as he:
        raise he
    except Exception as e:
        print(f"SETTLEMENT ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/settlements/{cafe_id}/expenses")
async def get_settlement_expenses(cafe_id: str, start: str, end: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        res = supabase.table("cafe_expenses").select("*").eq("cafe_id", cafe_id).gte("created_at", start).lte("created_at", end).order("created_at", desc=True).execute()
        return {"data": res.data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# --- Models ---
class CafeCreate(BaseModel):
    name: str
    address: str
    owner_name: str
    phone_no: str
    cafe_type: str
    commission_rs: float
    username: str
    password: str
    inner_password: str
    initial_investment: float
    is_demo: bool = False
    closing_time: Optional[str] = "00:00" # 24h format HH:MM
    is_commission_active: bool = True
    admin_commission_amount: float = 0.0
    settlement_day: Optional[int] = 1
    discount_type: str = "fixed" # "fixed" or "percentage"

class CafeSettingsUpdate(BaseModel):
    closing_time: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    inner_password: Optional[str] = None
    commission_rs: Optional[float] = None
    is_commission_active: Optional[bool] = None
    admin_commission_amount: Optional[float] = None
    discount_type: Optional[str] = None
    last_settlement_date: Optional[str] = None
    settlement_day: Optional[int] = None

class TableCreate(BaseModel):
    cafe_id: str
    name: str
    quantity: int
    price: float

class ExpenseCreate(BaseModel):
    cafe_id: Optional[str] = None
    name: str
    amount: float
    category: str
    date: str

class WalletOrderCreate(BaseModel):
    cafe_id: str
    amount: float

class WalletPaymentVerify(BaseModel):
    cafe_id: str
    amount: float
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str

class CafeLookupRequest(BaseModel):
    identifier: str

# --- Routes ---
@app.get("/")
def root():
    return {"message": "Multi Poll Cafe API is running"}

@app.get("/health")
def health():
    return {"status": "healthy", "db": "connected" if supabase else "disconnected"}

# --- Cafe Management ---
@app.get("/api/cafes")
async def get_cafes():
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafes").select("*").order("created_at", desc=True).execute()
        return {"data": response.data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/cafes/{cafe_id}")
async def get_cafe(cafe_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafes").select("*").eq("id", cafe_id).execute()
        if not response.data:
            raise HTTPException(status_code=404, detail="Cafe not found")
        return {"data": response.data[0]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/public/cafe-lookup")
async def public_cafe_lookup(req: CafeLookupRequest):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # Search by phone_no or username
        res = supabase.table("cafes").select("id, name, owner_name, phone_no, username").or_(f"phone_no.eq.{req.identifier},username.eq.{req.identifier}").execute()
        if not res.data:
            raise HTTPException(status_code=404, detail="No cafe found with this phone number or username")
        return {"status": "success", "data": res.data[0]}
    except Exception as e:
        print(f"PUBLIC LOOKUP ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/cafes")
async def create_cafe(cafe: CafeCreate):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        data = cafe.model_dump()
        print(f"INCOMING DATA: {data}")
        response = supabase.table("cafes").insert(data).execute()
        return {"message": "Cafe registered successfully", "data": response.data}
    except Exception as e:
        print(f"DATABASE ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/cafes/{cafe_id}/reset")
async def reset_cafe(cafe_id: str):
    """Resets all data for a cafe (bookings, sales, expenses, transactions) while KEEPING tables and menu."""
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # Get booking IDs to clear items
        bk_res = supabase.table("cafe_bookings").select("id").eq("cafe_id", cafe_id).execute()
        bk_ids = [b["id"] for b in (bk_res.data or [])]
        
        # 1. Clear booking items
        if bk_ids:
            try:
                for i in range(0, len(bk_ids), 100):
                    chunk = bk_ids[i:i+100]
                    supabase.table("booking_items").delete().in_("booking_id", chunk).execute()
            except Exception as e: print(f"Reset Item Error: {e}")
        
        # 2. Clear bookings
        try: supabase.table("cafe_bookings").delete().eq("cafe_id", cafe_id).execute()
        except Exception as e: print(f"Reset Booking Error: {e}")
        
        # 3. Clear sales
        try: supabase.table("cafe_sales").delete().eq("cafe_id", cafe_id).execute()
        except Exception as e: print(f"Reset Sales Error: {e}")
        
        # 4. Clear expenses
        try: supabase.table("cafe_expenses").delete().eq("cafe_id", cafe_id).execute()
        except Exception as e: print(f"Reset Expenses Error: {e}")
        
        # 5. Clear wallet transactions
        try: supabase.table("wallet_transactions").delete().eq("cafe_id", cafe_id).execute()
        except Exception as e: print(f"Reset Wallet Error: {e}")
        
        # 6. Clear monthly settlements (if the table exists)
        try: supabase.table("monthly_settlements").delete().eq("cafe_id", cafe_id).execute()
        except Exception as e: print(f"Reset Local Settle Error: {e}")
        
        # 7. Reset wallet balance to 0
        try: supabase.table("cafes").update({"wallet_balance": 0}).eq("id", cafe_id).execute()
        except Exception as e: print(f"Reset Balance Error: {e}")
        
        return {"message": "System reset successfully"}
    except Exception as e:
        print(f"RESET CAFE GLOBAL ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/cafes/{cafe_id}")
async def delete_cafe(cafe_id: str):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        print(f"--- ATTEMPTING DELETE FOR CAFE: {cafe_id} ---")
        
        # Helper to delete with multiple attempts (string and UUID)
        def robust_delete(table_name, column_name, val):
            print(f"Cleaning {table_name} where {column_name}={val}...")
            # Try string match
            supabase.table(table_name).delete().eq(column_name, val).execute()
            
            # Try UUID match (some DB drivers/setups are picky)
            try:
                from uuid import UUID
                supabase.table(table_name).delete().eq(column_name, str(UUID(val))).execute()
            except: pass

        # 1. Booking Items (special case)
        res = supabase.table("cafe_bookings").select("id").eq("cafe_id", cafe_id).execute()
        b_ids = [b["id"] for b in (res.data or [])]
        if b_ids:
            print(f"Deleting booking items for {len(b_ids)} bookings...")
            for bid in b_ids:
                supabase.table("booking_items").delete().eq("booking_id", bid).execute()

        # 2. Sequential deletion of all known tables
        tables_to_clear = [
            "wallet_transactions",
            "cafe_bookings",
            "cafe_sales",
            "cafe_expenses",
            "cafe_tables",
            "cafe_menu_items",
            "cafe_menu_categories",
            "monthly_settlements"
        ]
        
        for table in tables_to_clear:
            robust_delete(table, "cafe_id", cafe_id)

        # 3. Final attempt to delete the cafe
        print("Final attempt to delete cafe record...")
        response = supabase.table("cafes").delete().eq("id", cafe_id).execute()
        
        # If it still fails, it will raise an exception which we catch below
        print(f"--- SUCCESS: CAFE {cafe_id} DELETED ---")
        return {"message": "Cafe deleted successfully"}
        
    except Exception as e:
        print(f"DELETE ERROR: {e}")
        error_str = str(e)
        
        # If the error persists for wallet_transactions, try a desperate measure
        if "wallet_transactions" in error_str:
            print("DESPERATE MEASURE: Deleting ALL wallet transactions with matching cafe_id string...")
            try:
                # Some Supabase setups have issues with .eq() on UUIDs if not cast
                # We'll try to find any record and see the type
                test = supabase.table("wallet_transactions").select("*").limit(1).execute()
                print(f"Debug table sample: {test.data}")
                
                # Try delete again with no-op filter to bypass some protections
                supabase.table("wallet_transactions").delete().neq("amount", -999999).eq("cafe_id", cafe_id).execute()
                
                # Try one last time to delete the cafe
                supabase.table("cafes").delete().eq("id", cafe_id).execute()
                return {"message": "Cafe deleted after desperate cleanup"}
            except Exception as e2:
                print(f"Desperate measure failed: {e2}")
        
        raise HTTPException(status_code=500, detail=error_str)

@app.put("/api/cafe-settings/{cafe_id}")
async def update_cafe_settings(cafe_id: str, settings: CafeSettingsUpdate):
    print(f"UPDATING SETTINGS FOR CAFE: {cafe_id}")
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        data = settings.model_dump(exclude_none=True)
        response = supabase.table("cafes").update(data).eq("id", cafe_id).execute()
        return {"message": "Settings updated", "data": response.data}
    except Exception as e:
        print(f"UPDATE CAFE SETTINGS ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Wallet Management ---
@app.post("/api/wallet/create-order")
async def create_wallet_order(req: WalletOrderCreate):
    if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
        raise HTTPException(status_code=500, detail="Razorpay Keys are missing in backend .env")
    
    if not razorpay_client:
        raise HTTPException(status_code=500, detail="Razorpay client failed to initialize. Make sure 'razorpay' package is installed.")
        
    try:
        amount_paise = int(req.amount * 100)
        data = {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": f"wt_{req.cafe_id[:8]}_{int(datetime.now().timestamp())}",
            "notes": {
                "cafe_id": req.cafe_id,
                "type": "wallet_recharge"
            }
        }
        order = razorpay_client.order.create(data=data)
        return order
    except Exception as e:
        print(f"RAZORPAY ORDER ERROR: {e}")
        raise HTTPException(status_code=500, detail=f"Razorpay Error: {str(e)}")

@app.post("/api/wallet/verify-payment")
async def verify_wallet_payment(req: WalletPaymentVerify):
    if not razorpay_client:
        raise HTTPException(status_code=500, detail="Razorpay not configured")
    try:
        # Verify Signature
        params_dict = {
            'razorpay_order_id': req.razorpay_order_id,
            'razorpay_payment_id': req.razorpay_payment_id,
            'razorpay_signature': req.razorpay_signature
        }
        print(f"VERIFYING PAYMENT: {params_dict}")
        razorpay_client.utility.verify_payment_signature(params_dict)
        
        # 1. Update Cafe Wallet Balance
        # First get current balance
        cafe_res = supabase.table("cafes").select("wallet_balance").eq("id", req.cafe_id).execute()
        current_balance = 0
        if cafe_res.data:
            current_balance = float(cafe_res.data[0].get("wallet_balance") or 0)
        
        new_balance = current_balance + req.amount
        supabase.table("cafes").update({"wallet_balance": new_balance}).eq("id", req.cafe_id).execute()
        
        # 2. Record Transaction
        tx_data = {
            "cafe_id": req.cafe_id,
            "amount": req.amount,
            "type": "credit",
            "description": "Wallet Topup (Razorpay)",
            "razorpay_order_id": req.razorpay_order_id,
            "razorpay_payment_id": req.razorpay_payment_id,
            "status": "success"
        }
        supabase.table("wallet_transactions").insert(tx_data).execute()
        
        return {"status": "success", "new_balance": new_balance}
    except Exception as e:
        print(f"PAYMENT VERIFICATION ERROR: {e}")
        # Log failed transaction if possible
        try:
            tx_data = {
                "cafe_id": req.cafe_id,
                "amount": req.amount,
                "type": "credit",
                "description": f"Failed Topup: {str(e)}",
                "razorpay_order_id": req.razorpay_order_id,
                "status": "failed"
            }
            supabase.table("wallet_transactions").insert(tx_data).execute()
        except: pass
        raise HTTPException(status_code=400, detail=f"Payment verification failed: {str(e)}")

@app.get("/api/wallet/history/{cafe_id}")
async def get_wallet_history(cafe_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta
        thirty_days_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        res = supabase.table("wallet_transactions").select("*").eq("cafe_id", cafe_id).gte("created_at", thirty_days_ago).order("created_at", desc=True).limit(50).execute()
        return {"data": res.data or []}
    except Exception as e:
        print(f"FETCH WALLET HISTORY ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/super-admin/wallet-history")
async def get_all_wallet_history():
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta
        thirty_days_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        # Fetch all wallet transactions and join with cafes to get the name
        res = supabase.table("wallet_transactions").select("*, cafes(name)").gte("created_at", thirty_days_ago).order("created_at", desc=True).limit(100).execute()
        return {"data": res.data or []}
    except Exception as e:
        print(f"FETCH GLOBAL WALLET HISTORY ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/admin/platform-expenses-all")
async def get_all_platform_expenses():
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # Fetch all expenses across the platform
        res = supabase.table("cafe_expenses").select("*").order("date", desc=True).execute()
        return {"data": res.data or []}
    except Exception as e:
        print(f"FETCH GLOBAL EXPENSES ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Expense Management ---
@app.get("/api/expenses/{cafe_id}")
async def get_expenses(cafe_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # Get last settlement date to show only "fresh" expenses
        cafe_res = supabase.table("cafes").select("last_settlement_date").eq("id", cafe_id).execute()
        last_settlement = None
        if cafe_res.data:
            last_settlement = cafe_res.data[0].get("last_settlement_date")
            
        query = supabase.table("cafe_expenses").select("*").eq("cafe_id", cafe_id)
        if last_settlement:
            # We use created_at for strict settlement filtering
            query = query.gt("created_at", last_settlement)
            
        response = query.order("date", desc=True).execute()
        return {"data": response.data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/expenses")
async def create_expense(expense: ExpenseCreate):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafe_expenses").insert(expense.model_dump()).execute()
        return {"message": "Expense added", "data": response.data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/expenses/{expense_id}")
async def delete_expense(expense_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        print(f"DELETING EXPENSE: id={expense_id}")
        result = supabase.table("cafe_expenses").delete().eq("id", expense_id).execute()
        print(f"DELETE RESULT: {result.data}")
        return {"message": "Expense deleted", "deleted": result.data}
    except Exception as e:
        print(f"DELETE EXPENSE ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Table Management ---
@app.get("/api/tables/cafe/{cafe_id}")
async def get_tables(cafe_id: str):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        print(f"FETCHING TABLES FOR CAFE: {cafe_id}")
        response = supabase.table("cafe_tables").select("*").eq("cafe_id", cafe_id).execute()
        print(f"FOUND TABLES: {len(response.data)}")
        return {"data": response.data}
    except Exception as e:
        print(f"FETCH TABLES ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/tables")
async def create_table(table: TableCreate):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        data = table.model_dump()
        print(f"ADDING TABLE: {data}")
        response = supabase.table("cafe_tables").insert(data).execute()
        return {"message": "Table added successfully", "data": response.data}
    except Exception as e:
        print(f"TABLE ADD ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/tables/{table_id}")
async def update_table(table_id: str, table: TableCreate):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        data = table.model_dump()
        supabase.table("cafe_tables").update(data).eq("id", table_id).execute()
        return {"message": "Table updated successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/tables/{table_id}")
async def delete_table(table_id: str):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        supabase.table("cafe_tables").delete().eq("id", table_id).execute()
        return {"message": "Table deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# --- Booking Management ---
class BookingCreate(BaseModel):
    cafe_id: str
    table_id: str
    table_name: str
    customer_name: str
    customer_phone: str
    start_time: str
    price_per_hour: float = 0.0

class BookingEnd(BaseModel):
    end_time: str
    total_amount: float
    payment_method: Optional[str] = "Online"
    discount: float = 0.0
    extra_amount: float = 0.0
    items: List[dict] = []

@app.post("/api/bookings/start")
async def start_booking(booking: BookingCreate):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        data = booking.model_dump()
        response = supabase.table("cafe_bookings").insert(data).execute()
        return {"message": "Session started", "data": response.data}
    except Exception as e:
        print(f"START BOOKING ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/bookings/active/{cafe_id}")
async def get_active_bookings(cafe_id: str):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafe_bookings").select("*").eq("cafe_id", cafe_id).is_("end_time", "null").execute()
        return {"data": response.data}
    except Exception as e:
        print(f"FETCH ACTIVE BOOKINGS ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/bookings/end/{booking_id}")
async def end_booking(booking_id: str, booking: BookingEnd):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # 1. Fetch current booking to get cafe_id and customer name
        booking_res = supabase.table("cafe_bookings").select("*").eq("id", booking_id).execute()
        if not booking_res.data:
            raise HTTPException(status_code=404, detail="Booking not found")
        curr_booking = booking_res.data[0]
        
        # 2. Update booking (strip payment_method as the column is missing in cafe_bookings)
        data = booking.model_dump()
        
        # Robustly extract payment method
        pay_method = data.get("payment_method")
        if not pay_method:
            pay_method = "Online"
            
        print(f"ENDING SESSION: BookingID={booking_id}, Method={pay_method}, Amount={booking.total_amount}")
        
        # 2. Update booking - Only send end_time as other fields belong to history/sales
        update_payload = {"end_time": booking.end_time}
        response = supabase.table("cafe_bookings").update(update_payload).eq("id", booking_id).execute()
        
        # 3. Create a sale record to track the payment
        # Fetch actual items from the database to ensure we have the names and prices
        items_res = supabase.table("booking_items").select("*, cafe_menu_items(name, price)").eq("booking_id", booking_id).execute()
        db_items = items_res.data or []
        
        processed_items = []
        for itm in db_items:
            # Try to get name from booking_items column first, then from the joined menu items
            m_item = itm.get("cafe_menu_items") or {}
            processed_items.append({
                "name": itm.get("name") or m_item.get("name") or "Unnamed Item",
                "price": itm.get("price") or m_item.get("price") or 0,
                "quantity": itm.get("quantity") or 1
            })

        if not processed_items:
            # Fallback for sessions with no items
            processed_items = [{"booking_id": str(booking_id), "table_name": curr_booking.get("table_name")}]

        sale_data = {
            "cafe_id": curr_booking["cafe_id"],
            "customer_name": f"{curr_booking.get('customer_name', 'Table Customer')} [{booking_id}]",
            "total_amount": booking.total_amount,
            "payment_method": pay_method,
            "order_type": "Table",
            "discount": booking.discount,
            "extra_amount": booking.extra_amount,
            "items": processed_items
        }
        print(f"CREATING SALE RECORD: {sale_data}")
        supabase.table("cafe_sales").insert(sale_data).execute()
        
        # 4. Deduct Platform Fee (Commission) from Wallet
        try:
            cafe_id = curr_booking.get("cafe_id")
            print(f"DEBUG: Attempting commission deduction for cafe_id: {cafe_id}")
            
            cafe_res = supabase.table("cafes").select("commission_rs, wallet_balance").eq("id", cafe_id).execute()
            if cafe_res.data:
                comm = float(cafe_res.data[0].get("commission_rs") or 0)
                balance = float(cafe_res.data[0].get("wallet_balance") or 0)
                print(f"DEBUG: Found Cafe. Commission: {comm}, Current Balance: {balance}")
                
                if comm > 0:
                    new_balance = balance - comm
                    # Update cafe balance
                    upd_res = supabase.table("cafes").update({"wallet_balance": new_balance}).eq("id", cafe_id).execute()
                    print(f"DEBUG: Update Response: {upd_res.data}")
                    
                    # Record debit in wallet_transactions
                    tx_data = {
                        "cafe_id": cafe_id,
                        "amount": comm,
                        "type": "debit",
                        "description": f"Platform Fee: Table {curr_booking.get('table_name')} settled",
                        "status": "success"
                    }
                    supabase.table("wallet_transactions").insert(tx_data).execute()
                    print(f"COMMISSION DEDUCTED: {comm} from {cafe_id}. New Balance: {new_balance}")
                else:
                    print("DEBUG: Commission is 0, skipping deduction.")
            else:
                print(f"DEBUG: No cafe found in database with ID: {cafe_id}")
        except Exception as e:
            print(f"COMMISSION DEDUCTION ERROR (Non-blocking): {e}")

        return {"message": "Session ended", "data": response.data}
    except Exception as e:
        print(f"END BOOKING ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Platform Settlement System (Super Admin) ---

async def run_platform_settlement():
    """Snapshot the current month's platform earnings/expenses and save to platform_settlements."""
    if not supabase:
        return False
    try:
        now = datetime.now(timezone.utc)
        # Period: 1st of current month 00:00 UTC to now
        period_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        # Fetch the last platform settlement to get true period_start
        last_res = supabase.table("platform_settlements").select("*").order("created_at", desc=True).limit(1).execute()
        if last_res.data:
            last_dt = datetime.fromisoformat(last_res.data[0]["period_end"].replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            period_start = last_dt
        
        period_end = now
        period_start_str = period_start.isoformat()
        period_end_str = period_end.isoformat()
        
        # Calculate total platform commission (debits) in this period
        tx_res = supabase.table("wallet_transactions").select("amount").eq("type", "debit").gte("created_at", period_start_str).lte("created_at", period_end_str).execute()
        total_earnings = sum(float(tx.get("amount") or 0) for tx in (tx_res.data or []))
        
        # Calculate total platform expenses in this period
        exp_res = supabase.table("cafe_expenses").select("amount").gte("date", period_start.strftime("%Y-%m-%d")).lte("date", period_end.strftime("%Y-%m-%d")).execute()
        total_expenses = sum(float(e.get("amount") or 0) for e in (exp_res.data or []))
        
        net_profit = total_earnings - total_expenses
        month_label = period_start.strftime("%B %Y")
        
        # Insert settlement record
        supabase.table("platform_settlements").insert({
            "period_start": period_start_str,
            "period_end": period_end_str,
            "month_label": month_label,
            "total_earnings": total_earnings,
            "total_expenses": total_expenses,
            "net_profit": net_profit
        }).execute()
        
        print(f"PLATFORM SETTLEMENT DONE: {month_label}, Earnings={total_earnings}, Expenses={total_expenses}, Net={net_profit}")
        return True
    except Exception as e:
        print(f"PLATFORM SETTLEMENT ERROR: {e}")
        return False

@app.post("/api/super-admin/settle-now")
async def manual_platform_settle():
    """Manually trigger a platform settlement (Super Admin only)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    success = await run_platform_settlement()
    if success:
        return {"message": "Platform settled successfully!"}
    raise HTTPException(status_code=500, detail="Settlement failed")

@app.get("/api/super-admin/platform-settlements")
async def get_platform_settlements():
    """Fetch all platform settlement history records."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        res = supabase.table("platform_settlements").select("*").order("created_at", desc=True).execute()
        return {"data": res.data or []}
    except Exception as e:
        print(f"PLATFORM SETTLEMENTS FETCH ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/super-admin/platform-settlements/{settlement_id}/expenses")
async def get_platform_settlement_expenses(settlement_id: str):
    """Fetch all expenses that fell within a specific platform settlement period."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        # Get the settlement record to find the period
        s_res = supabase.table("platform_settlements").select("*").eq("id", settlement_id).execute()
        if not s_res.data:
            raise HTTPException(status_code=404, detail="Settlement not found")
        settlement = s_res.data[0]
        
        period_start_date = datetime.fromisoformat(settlement["period_start"].replace("Z", "+00:00")).strftime("%Y-%m-%d")
        period_end_date = datetime.fromisoformat(settlement["period_end"].replace("Z", "+00:00")).strftime("%Y-%m-%d")
        
        # Fetch expenses in this date range
        exp_res = supabase.table("cafe_expenses").select("*, cafes(name)").gte("date", period_start_date).lte("date", period_end_date).order("date", desc=True).execute()
        return {"data": exp_res.data or [], "settlement": settlement}
    except Exception as e:
        print(f"SETTLEMENT EXPENSES ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Global Stats ---
@app.get("/api/stats/summary")
async def get_stats_summary():
    if not supabase: return {"today_earnings": 0, "monthly_earnings": 0, "active_cafes": 0, "today_bookings": 0, "total_investment": 0, "month_expenses": 0}
    try:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        # Get all demo cafe IDs for robust filtering
        demo_cafes_res = supabase.table("cafes").select("id").eq("is_demo", True).execute()
        demo_cafe_ids = set([c["id"] for c in (demo_cafes_res.data or [])])
        
        # 1. Today's Commission Earnings (debits from NON-DEMO cafe wallets)
        tx_today = supabase.table("wallet_transactions").select("amount, cafe_id").eq("type", "debit").eq("status", "success").gte("created_at", today_start.isoformat()).execute()
        today_earnings = sum(float(tx.get("amount") or 0) for tx in (tx_today.data or []) if tx.get("cafe_id") not in demo_cafe_ids)

        # 2. Monthly Commission Earnings
        tx_month = supabase.table("wallet_transactions").select("amount, cafe_id").eq("type", "debit").eq("status", "success").gte("created_at", month_start.isoformat()).execute()
        monthly_earnings = sum(float(tx.get("amount") or 0) for tx in (tx_month.data or []) if tx.get("cafe_id") not in demo_cafe_ids)

        # 3. Active Cafes (Excluding demo)
        cafes_res = supabase.table("cafes").select("id, initial_investment, is_demo", count="exact").execute()
        all_cafes = cafes_res.data or []
        active_cafes = len([c for c in all_cafes if not c.get("is_demo")])

        # 4. Today's Bookings (global, excluding demo)
        bookings_today = supabase.table("cafe_bookings").select("id, cafe_id").gte("start_time", today_start.isoformat()).execute()
        today_bookings = len([b for b in (bookings_today.data or []) if b.get("cafe_id") not in demo_cafe_ids])

        # 5. Total Initial Investment across all NON-DEMO cafes
        total_investment = sum(float(c.get("initial_investment") or 0) for c in all_cafes if not c.get("is_demo"))

        # 6. Month Platform Expenses (excluding demo)
        try:
            exp_res = supabase.table("cafe_expenses").select("amount, cafe_id").gte("date", month_start.strftime("%Y-%m-%d")).execute()
            month_expenses = sum(float(e.get("amount") or 0) for e in (exp_res.data or []) if e.get("cafe_id") not in demo_cafe_ids)
        except:
            month_expenses = 0

        # 7. All-time total commission earned (CUMULATIVE — excluding demo)
        all_debits = supabase.table("wallet_transactions").select("amount, cafe_id").eq("type", "debit").eq("status", "success").execute()
        total_all_time_earnings = sum(float(tx.get("amount") or 0) for tx in (all_debits.data or []) if tx.get("cafe_id") not in demo_cafe_ids)

        return {
            "today_earnings": today_earnings,
            "monthly_earnings": monthly_earnings,
            "active_cafes": active_cafes,
            "today_bookings": today_bookings,
            "total_investment": total_investment,
            "month_expenses": month_expenses,
            "total_all_time_earnings": total_all_time_earnings
        }
    except Exception as e:
        print(f"STATS ERROR: {e}")
        return {"today_earnings": 0, "monthly_earnings": 0, "active_cafes": 0, "today_bookings": 0, "total_investment": 0, "month_expenses": 0, "total_all_time_earnings": 0}


# --- Super Admin: Per-Cafe Stats for Dashboard Table ---
@app.get("/api/super-admin/cafe-stats")
async def get_super_admin_cafe_stats():
    """Returns per-cafe stats: total commission earned, monthly bookings, wallet balance"""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone
        # Get all cafes
        cafes_res = supabase.table("cafes").select("id, name, commission_rs, wallet_balance, initial_investment, is_demo").execute()
        cafes = cafes_res.data or []
        
        # Get ALL debit transactions (commission deductions) grouped by cafe
        all_debits = supabase.table("wallet_transactions").select("cafe_id, amount").eq("type", "debit").execute()
        debit_data = all_debits.data or []
        
        # Get this month's bookings per cafe
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month_bookings = supabase.table("cafe_bookings").select("cafe_id").not_.is_("end_time", "null").gte("end_time", month_start.isoformat()).execute()
        booking_data = month_bookings.data or []
        
        # Build per-cafe earnings map
        cafe_earnings = {}
        for tx in debit_data:
            cid = tx.get("cafe_id")
            cafe_earnings[cid] = cafe_earnings.get(cid, 0) + float(tx.get("amount") or 0)
        
        # Build per-cafe booking count map
        cafe_bookings_map = {}
        for b in booking_data:
            cid = b.get("cafe_id")
            cafe_bookings_map[cid] = cafe_bookings_map.get(cid, 0) + 1
        
        # Build result
        result = []
        for cafe in cafes:
            cid = cafe["id"]
            total_earned = cafe_earnings.get(cid, 0)
            investment = float(cafe.get("initial_investment") or 0)
            recovery_pct = round((total_earned / investment * 100), 1) if investment > 0 else 0
            result.append({
                "id": cid,
                "name": cafe["name"],
                "commission_rs": cafe.get("commission_rs", 0),
                "wallet_balance": float(cafe.get("wallet_balance") or 0),
                "total_earned": total_earned,
                "month_bookings": cafe_bookings_map.get(cid, 0),
                "initial_investment": investment,
                "recovery_pct": min(recovery_pct, 100),
                "is_demo": cafe.get("is_demo", False)
            })
        
        return {"data": result}
    except Exception as e:
        print(f"SUPER ADMIN CAFE STATS ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# --- Super Admin: Daily Earning History (Last 7 days) ---
@app.get("/api/super-admin/daily-earnings")
async def get_daily_earnings():
    """Returns commission earnings and booking counts for each of the last 7 days (Excluding Demo)"""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        days = []
        
        # Get demo cafe IDs
        demo_cafes_res = supabase.table("cafes").select("id").eq("is_demo", True).execute()
        demo_cafe_ids = set([c["id"] for c in (demo_cafes_res.data or [])])

        for i in range(7):
            day_start = today_start - timedelta(days=i)
            day_end = day_start + timedelta(days=1)
            
            # Commission earned this day (Excluding Demo)
            tx_res = supabase.table("wallet_transactions").select("amount, cafe_id").eq("type", "debit").eq("status", "success").gte("created_at", day_start.isoformat()).lt("created_at", day_end.isoformat()).execute()
            day_earnings = sum(float(tx.get("amount") or 0) for tx in (tx_res.data or []) if tx.get("cafe_id") not in demo_cafe_ids)
            
            # Bookings settled this day (Excluding Demo)
            bk_res = supabase.table("cafe_bookings").select("id, cafe_id").not_.is_("end_time", "null").gte("end_time", day_start.isoformat()).lt("end_time", day_end.isoformat()).execute()
            day_bookings = len([b for b in (bk_res.data or []) if b.get("cafe_id") not in demo_cafe_ids])
            
            days.append({
                "date": day_start.strftime("%Y-%m-%d"),
                "date_label": day_start.strftime("%a, %d %b"),
                "earnings": day_earnings,
                "bookings": day_bookings
            })
        
        return {"data": days}
    except Exception as e:
        print(f"DAILY EARNINGS ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# --- Super Admin: Per-Cafe Detail Stats (for CafeDetailsView) ---
@app.get("/api/super-admin/cafe-detail-stats/{cafe_id}")
async def get_cafe_detail_stats(cafe_id: str):
    """Detailed stats for a single cafe: today/monthly bookings, commission, expenses, profit"""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        
        # Today's bookings for this cafe
        today_bk = supabase.table("cafe_bookings").select("id", count="exact").eq("cafe_id", cafe_id).not_.is_("end_time", "null").gte("end_time", today_start.isoformat()).execute()
        today_bookings = today_bk.count or 0
        
        # Today's commission from this cafe
        today_tx = supabase.table("wallet_transactions").select("amount").eq("cafe_id", cafe_id).eq("type", "debit").gte("created_at", today_start.isoformat()).execute()
        today_commission = sum(float(tx.get("amount") or 0) for tx in (today_tx.data or []))
        
        # Monthly commission from this cafe
        month_tx = supabase.table("wallet_transactions").select("amount").eq("cafe_id", cafe_id).eq("type", "debit").gte("created_at", month_start.isoformat()).execute()
        monthly_commission = sum(float(tx.get("amount") or 0) for tx in (month_tx.data or []))
        
        # Monthly bookings for this cafe
        month_bk = supabase.table("cafe_bookings").select("id", count="exact").eq("cafe_id", cafe_id).not_.is_("end_time", "null").gte("end_time", month_start.isoformat()).execute()
        monthly_bookings = month_bk.count or 0
        
        # Monthly expenses for this cafe
        try:
            exp_res = supabase.table("cafe_expenses").select("amount").eq("cafe_id", cafe_id).gte("date", month_start.strftime("%Y-%m-%d")).execute()
            monthly_expenses = sum(float(e.get("amount") or 0) for e in (exp_res.data or []))
        except:
            monthly_expenses = 0
        
        # All-time total commission
        all_tx = supabase.table("wallet_transactions").select("amount").eq("cafe_id", cafe_id).eq("type", "debit").execute()
        total_commission = sum(float(tx.get("amount") or 0) for tx in (all_tx.data or []))
        
        return {
            "today_bookings": today_bookings,
            "today_commission": today_commission,
            "monthly_commission": monthly_commission,
            "monthly_bookings": monthly_bookings,
            "monthly_expenses": monthly_expenses,
            "net_profit": monthly_commission - monthly_expenses,
            "total_commission": total_commission
        }
    except Exception as e:
        print(f"CAFE DETAIL STATS ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# --- Menu Management ---
class MenuCategory(BaseModel):
    cafe_id: str
    name: str

class MenuItem(BaseModel):
    cafe_id: str
    category_id: str
    name: str
    price: float

@app.get("/api/menu/categories/{cafe_id}")
async def get_menu_categories(cafe_id: str):
    if not supabase: return {"data": []}
    response = supabase.table("cafe_menu_categories").select("*").eq("cafe_id", cafe_id).execute()
    return {"data": response.data}

@app.post("/api/menu/categories")
async def create_menu_category(cat: MenuCategory):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        print(f"Attempting to create category: {cat.model_dump()}")
        response = supabase.table("cafe_menu_categories").insert(cat.model_dump()).execute()
        print(f"Supabase Response: {response}")
        return {"data": response.data}
    except Exception as e:
        print(f"CREATE CATEGORY ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/menu/items/{cafe_id}")
async def get_menu_items(cafe_id: str):
    if not supabase: return {"data": []}
    # Join with categories to get category names
    response = supabase.table("cafe_menu_items").select("*, cafe_menu_categories(name)").eq("cafe_id", cafe_id).execute()
    return {"data": response.data}

@app.post("/api/menu/items")
async def create_menu_item(item: MenuItem):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        print(f"Attempting to create item: {item.model_dump()}")
        response = supabase.table("cafe_menu_items").insert(item.model_dump()).execute()
        print(f"Supabase Response: {response}")
        return {"data": response.data}
    except Exception as e:
        print(f"CREATE ITEM ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class MenuItemUpdate(BaseModel):
    price: float

@app.put("/api/menu/items/{item_id}")
async def update_menu_item(item_id: str, item_update: MenuItemUpdate):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafe_menu_items").update({"price": item_update.price}).eq("id", item_id).execute()
        return {"data": response.data}
    except Exception as e:
        print(f"UPDATE ITEM ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/menu/items/{item_id}")
async def delete_menu_item(item_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    supabase.table("cafe_menu_items").delete().eq("id", item_id).execute()
    return {"message": "Item deleted"}

# --- Booking Items (Orders) ---
class BookingItemCreate(BaseModel):
    booking_id: str
    item_id: str
    name: str
    price: float
    quantity: int = 1

@app.post("/api/bookings/items")
async def add_booking_item(item: BookingItemCreate):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    response = supabase.table("booking_items").insert(item.model_dump()).execute()
    return {"data": response.data}

@app.get("/api/bookings/{booking_id}/items")
async def get_booking_items(booking_id: str):
    if not supabase: return {"data": []}
    response = supabase.table("booking_items").select("*, cafe_menu_items(*)").eq("booking_id", booking_id).execute()
    return {"data": response.data}

@app.delete("/api/bookings/items/{item_id}")
async def delete_booking_item(item_id: str):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    supabase.table("booking_items").delete().eq("id", item_id).execute()
    return {"message": "Item removed from booking"}

@app.get("/api/history/{cafe_id}")
async def get_history(cafe_id: str):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta
        thirty_days_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        
        print(f"FETCHING 30-DAY HISTORY FOR CAFE: {cafe_id}")
        # Fetch ended bookings (Tables)
        all_bookings = supabase.table("cafe_bookings").select("*").eq("cafe_id", cafe_id).gte("created_at", thirty_days_ago).execute()
        ended_bookings = [b for b in all_bookings.data if b.get("end_time") is not None]
        
        # Fetch ALL sales for this cafe
        sales_res = supabase.table("cafe_sales").select("*").eq("cafe_id", cafe_id).gte("created_at", thirty_days_ago).order("created_at", desc=True).execute()
        all_sales = sales_res.data or []
        
        # Merge payment_method from sales into bookings
        for b in ended_bookings:
            b_id_str = str(b.get("id"))
            match_str = f"[{b_id_str}]"
            
            # Default to Online if no match found
            b["payment_method"] = "Online"
            
            for s in all_sales:
                c_name = s.get("customer_name", "")
                items = s.get("items", [])
                
                # Robust matching: Check items list first (metadata), then fall back to string match in name
                found = False
                if isinstance(items, list):
                    found = any(str(item.get("booking_id")) == b_id_str for item in items)
                
                if not found:
                    found = match_str in c_name
                
                if found:
                    b["payment_method"] = s.get("payment_method", "Online")
                    b["discount"] = s.get("discount", 0)
                    b["extra_amount"] = s.get("extra_amount", 0)
                    b["total_amount"] = s.get("total_amount", b.get("total_amount"))
                    b["items"] = s.get("items", [])
                    break
        
        # Sort ended bookings by end_time desc
        ended_bookings.sort(key=lambda x: x.get("end_time", ""), reverse=True)
        
        # Only return TakeAway orders as separate "sales" in history to avoid doubling up
        takeaway_sales = [s for s in all_sales if s.get("order_type") == "TakeAway"]
        
        print(f"FOUND {len(ended_bookings)} ENDED BOOKINGS AND {len(takeaway_sales)} TAKEAWAY SALES")
        
        return {
            "bookings": ended_bookings,
            "sales": takeaway_sales
        }
    except Exception as e:
        print(f"FETCH HISTORY ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def run_settlement_logic(cafe_id: str, existing_analytics=None):
    """Core logic to snapshot current data and reset the month"""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    
    # Get current state
    # If we already have analytics, use them, otherwise fetch
    analytics = existing_analytics if existing_analytics else await get_analytics(cafe_id, skip_auto_settle=True)
    
    # 2. Create settlement record
    settlement_data = {
        "cafe_id": cafe_id,
        "month_label": now.strftime("%B %Y"),
        "start_date": analytics.get("business_date"),
        "end_date": now.isoformat(),
        "total_sales": analytics.get("month_sales"),
        "total_expenses": analytics.get("month_expenses"),
        "net_profit": analytics.get("net_profit"),
        "settlement_day": analytics.get("settlement_day", 1) # Added to track which day was used
    }
    
    try:
        supabase.table("monthly_settlements").insert(settlement_data).execute()
    except Exception as se:
        print(f"DATABASE ERROR during auto-settle: {se}")
        # If settlement_day column doesn't exist, try again without it
        try:
            del settlement_data["settlement_day"]
            supabase.table("monthly_settlements").insert(settlement_data).execute()
        except:
            return False 
    
    # 3. Update last_settlement_date on cafe
    supabase.table("cafes").update({"last_settlement_date": now.isoformat()}).eq("id", cafe_id).execute()
    return True

@app.get("/api/analytics/{cafe_id}")
async def get_analytics(cafe_id: str, skip_auto_settle: bool = False):
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        from datetime import datetime, timezone, timedelta, time
        
        # 1. Fetch Cafe Settings
        cafe_res = supabase.table("cafes").select("closing_time, last_settlement_date, settlement_day").eq("id", cafe_id).execute()
        closing_time_str = "00:00"
        last_settlement_str = None
        settlement_day = 1
        if cafe_res.data:
            closing_time_str = cafe_res.data[0].get("closing_time") or "00:00"
            last_settlement_str = cafe_res.data[0].get("last_settlement_date")
            settlement_day = cafe_res.data[0].get("settlement_day") or 1
            
        try:
            closing_h, closing_m = map(int, closing_time_str.split(":"))
            closing_t = time(closing_h, closing_m)
        except:
            closing_t = time(0, 0)
            closing_time_str = "00:00"

        # Use UTC for all logic
        now_utc = datetime.now(timezone.utc)
        business_today = (now_utc - timedelta(hours=closing_h, minutes=closing_m)).date()
        business_yesterday = business_today - timedelta(days=1)

        # --- AUTO-SETTLE CHECK ---
        warning = None
        if not skip_auto_settle:
            # Calculate when the settlement *should* happen for the current business month
            # It should happen on the settlement_day of the current month, at closing_time
            try:
                # Target settlement for this month
                target_dt = datetime.combine(business_today.replace(day=settlement_day), closing_t).replace(tzinfo=timezone.utc)
                
                # If we have passed the target date and last settlement was before it, settle now
                if now_utc > target_dt:
                    last_settle_dt = datetime.fromisoformat(last_settlement_str.replace("Z", "+00:00")).replace(tzinfo=timezone.utc) if last_settlement_str else None
                    if not last_settle_dt or last_settle_dt < target_dt:
                        print(f"AUTO-SETTLING for Cafe {cafe_id} (Target: {target_dt}, Now: {now_utc})")
                        # We need to calculate analytics AS THEY WERE at the threshold, 
                        # but for simplicity we'll settle with current stats.
                        success = await run_settlement_logic(cafe_id)
                        if success:
                            # Re-fetch settings after settlement
                            return await get_analytics(cafe_id, skip_auto_settle=True)
                
                # Warning logic: if settlement is within 24 hours
                time_to_settle = target_dt - now_utc
                if timedelta(0) < time_to_settle < timedelta(hours=24):
                    warning = f"Warning: Your fresh month starts in {int(time_to_settle.total_seconds() // 3600)} hours. Please add all your expenses now!"
                elif time_to_settle < timedelta(0):
                    # Check next month's settlement
                    try:
                        next_month = (business_today.replace(day=28) + timedelta(days=4)).replace(day=settlement_day)
                        next_target = datetime.combine(next_month, closing_t).replace(tzinfo=timezone.utc)
                        time_to_next = next_target - now_utc
                        if timedelta(0) < time_to_next < timedelta(hours=24):
                            warning = f"Warning: Your fresh month starts in {int(time_to_next.total_seconds() // 3600)} hours. Please add all your expenses now!"
                    except: pass
            except Exception as ae:
                print(f"AUTO-SETTLE CHECK ERROR: {ae}")

        def get_day_stats(date_obj):
            # start_dt is start of business day (UTC)
            start_dt = datetime.combine(date_obj, closing_t).replace(tzinfo=timezone.utc)
            # end_dt is 24h later
            end_dt = start_dt + timedelta(days=1)
            
            # Query sales between start and end of business day
            query = supabase.table("cafe_sales").select("*").eq("cafe_id", cafe_id).gte("created_at", start_dt.isoformat()).lt("created_at", end_dt.isoformat())
            
            # Intersection with last_settlement_date (Reset logic)
            if last_settlement_str:
                query = query.gt("created_at", last_settlement_str)
                
            s_res = query.execute()
            sales = s_res.data or []
            
            # Query bookings for this window (completed bookings)
            b_query = supabase.table("cafe_bookings").select("id").eq("cafe_id", cafe_id).not_.is_("end_time", "null").gte("end_time", start_dt.isoformat()).lt("end_time", end_dt.isoformat())
            
            if last_settlement_str:
                b_query = b_query.gt("end_time", last_settlement_str)
                
            b_res = b_query.execute()
            bookings = b_res.data or []
            
            total = sum(float(s.get("total_amount", 0)) for s in sales)
            online = sum(float(s.get("total_amount", 0)) for s in sales if s.get("payment_method") != "Cash")
            cash = sum(float(s.get("total_amount", 0)) for s in sales if s.get("payment_method") == "Cash")
            
            takeaways = [s for s in sales if s.get("order_type") == "TakeAway"]
            
            return {
                "total": total,
                "online": online,
                "cash": cash,
                "bookings": len(bookings),
                "takeaways": len(takeaways)
            }

        today_stats = get_day_stats(business_today)
        yesterday_stats = get_day_stats(business_yesterday)

        # Month stats (starting from last settlement or 1st of current business month)
        if last_settlement_str:
            try:
                # Handle ISO format from Supabase/Frontend
                m_start_dt = datetime.fromisoformat(last_settlement_str.replace("Z", "+00:00"))
                if m_start_dt.tzinfo is None:
                    m_start_dt = m_start_dt.replace(tzinfo=timezone.utc)
                month_start = m_start_dt.date()
            except:
                month_start = business_today.replace(day=1)
                m_start_dt = datetime.combine(month_start, closing_t).replace(tzinfo=timezone.utc)
        else:
            month_start = business_today.replace(day=1)
            m_start_dt = datetime.combine(month_start, closing_t).replace(tzinfo=timezone.utc)
            
        # End is start of tomorrow's business day
        m_end_dt = (datetime.combine(business_today + timedelta(days=1), closing_t)).replace(tzinfo=timezone.utc)
        
        m_s_res = supabase.table("cafe_sales").select("total_amount, payment_method").eq("cafe_id", cafe_id).gte("created_at", m_start_dt.isoformat()).lt("created_at", m_end_dt.isoformat()).execute()
        m_data = m_s_res.data or []
        month_sales = sum(float(s.get("total_amount", 0)) for s in m_data)
        month_online = sum(float(s.get("total_amount", 0)) for s in m_data if s.get("payment_method") != "Cash")
        month_cash = sum(float(s.get("total_amount", 0)) for s in m_data if s.get("payment_method") == "Cash")
        
        # Monthly Expenses
        try:
            m_e_res = supabase.table("cafe_expenses").select("*").eq("cafe_id", cafe_id).gte("date", month_start.isoformat()).execute()
            month_expenses = sum(float(e.get("amount", 0)) for e in (m_e_res.data or []))
            expense_count = len(m_e_res.data or [])
        except:
            month_expenses = 0
            expense_count = 0

        # Fetch settlement history
        settlements_res = supabase.table("monthly_settlements").select("*").eq("cafe_id", cafe_id).order("created_at", desc=True).execute()
        history = settlements_res.data or []

        return {
            "today": today_stats,
            "yesterday": yesterday_stats,
            "month_sales": month_sales,
            "month_online": month_online,
            "month_cash": month_cash,
            "month_expenses": month_expenses,
            "expense_count": expense_count,
            "net_profit": month_sales - month_expenses,
            "business_date": business_today.isoformat(),
            "history": history,
            "settlement_day": settlement_day,
            "warning": warning
        }
    except Exception as e:
        print(f"ANALYTICS ERROR: {e}")
        import traceback
        traceback.print_exc()
        # Return safe zeros instead of crashing the frontend
        return {
            "today": {"total": 0, "online": 0, "cash": 0, "bookings": 0, "takeaways": 0},
            "yesterday": {"total": 0, "online": 0, "cash": 0, "bookings": 0, "takeaways": 0},
            "month_sales": 0, "month_online": 0, "month_cash": 0,
            "month_expenses": 0, "expense_count": 0, "net_profit": 0,
            "history": [], "settlement_day": 1, "warning": None,
            "error": str(e)
        }

# --- Sales (Completed Orders) ---
class SaleCreate(BaseModel):
    cafe_id: str
    customer_name: str = "Take Away"
    total_amount: float
    payment_method: str
    order_type: str = "TakeAway"
    items: list = []

@app.post("/api/sales")
async def create_sale(sale: SaleCreate):
    if not supabase: raise HTTPException(status_code=500, detail="Supabase not configured")
    try:
        response = supabase.table("cafe_sales").insert(sale.model_dump()).execute()
        return {"data": response.data}
    except Exception as e:
        print(f"CREATE SALE ERROR: {e}")
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":


    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)

