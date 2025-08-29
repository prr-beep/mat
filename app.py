import pyodbc
import logging
import traceback
import os
from flask import Flask, jsonify, request, send_from_directory, g, Response
from flask_cors import CORS
from datetime import datetime, date

# --- CONFIGURATION ---
DB_SERVER = 'localhost'
DB_NAME = 'Resta'
DB_DRIVER = '{ODBC Driver 17 for SQL Server}'

DB_CONNECTION_STRING = (
    f'DRIVER={DB_DRIVER};'
    f'SERVER={DB_SERVER};'
    f'DATABASE={DB_NAME};'
    f'Trusted_Connection=yes;'
)

app = Flask(__name__, static_folder='.')
CORS(app)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# --- DB helpers ---
def get_db_connection():
    if 'db_conn' not in g:
        g.db_conn = pyodbc.connect(DB_CONNECTION_STRING, autocommit=False)
    return g.db_conn

@app.teardown_appcontext
def close_db_connection(exception):
    db = g.pop('db_conn', None)
    if db:
        try:
            db.close()
        except Exception:
            pass

def initialize_database():
    """
    Create required tables if they don't exist.
    - Products, Orders, OrderItems
    - RawMaterials, Recipes, RecipeIngredients
    - InventoryMovements
    - DailyReconciliations (accounting)
    """
    conn = None
    try:
        conn = pyodbc.connect(DB_CONNECTION_STRING)
        cursor = conn.cursor()
        # Products
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='Products' and xtype='U')
        CREATE TABLE Products (
          id INT IDENTITY(1,1) PRIMARY KEY,
          name NVARCHAR(255) NOT NULL,
          unit_price DECIMAL(10,2) NOT NULL,
          stock INT NOT NULL,
          image NVARCHAR(MAX),
          category NVARCHAR(100),
          description NVARCHAR(MAX)
        )
        """)
        # Orders
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='Orders' and xtype='U')
        CREATE TABLE Orders (
          id INT IDENTITY(1,1) PRIMARY KEY,
          customer_name NVARCHAR(255),
          phone NVARCHAR(50),
          address NVARCHAR(MAX),
          status NVARCHAR(50) DEFAULT 'pending',
          total DECIMAL(10,2),
          created_at DATETIME DEFAULT GETDATE()
        )
        """)
        # OrderItems
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='OrderItems' and xtype='U')
        CREATE TABLE OrderItems (
          id INT IDENTITY(1,1) PRIMARY KEY,
          order_id INT,
          product_id INT,
          quantity INT,
          price DECIMAL(10,2),
          FOREIGN KEY (order_id) REFERENCES Orders(id) ON DELETE CASCADE,
          FOREIGN KEY (product_id) REFERENCES Products(id)
        )
        """)
        # RawMaterials
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='RawMaterials' and xtype='U')
        CREATE TABLE RawMaterials (
          id INT IDENTITY(1,1) PRIMARY KEY,
          name NVARCHAR(255) NOT NULL,
          unit NVARCHAR(50) NOT NULL,
          stock DECIMAL(18,4) NOT NULL,
          cost DECIMAL(18,2) DEFAULT 0
        )
        """)
        # Recipes
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='Recipes' and xtype='U')
        CREATE TABLE Recipes (
          id INT IDENTITY(1,1) PRIMARY KEY,
          product_id INT NULL,
          product_name NVARCHAR(255) NULL,
          chef_name NVARCHAR(255) NULL,
          prep_time INT NULL,
          notes NVARCHAR(MAX) NULL,
          FOREIGN KEY (product_id) REFERENCES Products(id)
        )
        """)
        # RecipeIngredients (association)
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='RecipeIngredients' and xtype='U')
        CREATE TABLE RecipeIngredients (
          id INT IDENTITY(1,1) PRIMARY KEY,
          recipe_id INT,
          raw_material_id INT,
          quantity DECIMAL(18,4), -- quantity of raw material per 1 product
          FOREIGN KEY (recipe_id) REFERENCES Recipes(id) ON DELETE CASCADE,
          FOREIGN KEY (raw_material_id) REFERENCES RawMaterials(id)
        )
        """)
        # InventoryMovements (for products and raw materials)
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='InventoryMovements' and xtype='U')
        CREATE TABLE InventoryMovements (
          id INT IDENTITY(1,1) PRIMARY KEY,
          movement_date DATETIME DEFAULT GETDATE(),
          type NVARCHAR(50), -- sale/restock/adjust
          entity NVARCHAR(50), -- 'product' | 'raw'
          entity_id INT,
          entity_name NVARCHAR(255),
          quantity DECIMAL(18,4),
          resulting_stock DECIMAL(18,4)
        )
        """)
        # DailyReconciliations (accounting daily cuadres)
        cursor.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='DailyReconciliations' and xtype='U')
        CREATE TABLE DailyReconciliations (
          id INT IDENTITY(1,1) PRIMARY KEY,
          recon_date DATE,
          cash DECIMAL(18,2),
          card DECIMAL(18,2),
          other_income DECIMAL(18,2),
          raw_material_cost DECIMAL(18,2),
          expenses DECIMAL(18,2),
          notes NVARCHAR(MAX),
          created_at DATETIME DEFAULT GETDATE()
        )
        """)
        conn.commit()
        logging.info("Database initialized / verified")
    except Exception:
        logging.exception("initialize_database failed")
        if conn:
            try: conn.rollback()
            except: pass
    finally:
        if conn:
            try: conn.close()
            except: pass

# --- API helpers ---
def row_to_dict(cursor, row):
    cols = [c[0] for c in cursor.description]
    return dict(zip(cols, row))

# --- PRODUCTS ---
@app.route('/api/inventory/api/products/', methods=['GET'])
def get_products():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, name, unit_price, stock, image, category, description FROM Products ORDER BY id DESC")
        rows = cur.fetchall()
        data = [row_to_dict(cur, r) for r in rows]
        return jsonify(data)
    except Exception:
        logging.exception("get_products failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/products/', methods=['POST'])
def add_product():
    data = request.get_json() or {}
    name = data.get('name')
    unit_price = data.get('unit_price', 0)
    stock = data.get('stock', 0)
    image = data.get('image')
    category = data.get('category')
    description = data.get('description')
    if not name:
        return jsonify({"error":"name required"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO Products (name, unit_price, stock, image, category, description) VALUES (?, ?, ?, ?, ?, ?)",
                    name, unit_price, stock, image, category, description)
        conn.commit()
        cur.execute("SELECT TOP 1 id, name, unit_price, stock, image, category, description FROM Products ORDER BY id DESC")
        new = row_to_dict(cur, cur.fetchone())
        return jsonify(new), 201
    except Exception:
        logging.exception("add_product failed")
        return jsonify({"error":"failed"}), 500

@app.route('/api/inventory/api/products/<int:product_id>/', methods=['PUT'])
def update_product(product_id):
    data = request.get_json() or {}
    fields = []
    values = []
    allowed = ['name', 'unit_price', 'stock', 'image', 'category', 'description']
    for k in allowed:
        if k in data:
            fields.append(f"{k} = ?")
            values.append(data[k])
    if not fields:
        return jsonify({"error": "No fields to update"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        sql = f"UPDATE Products SET {', '.join(fields)} WHERE id = ?"
        values.append(product_id)
        cur.execute(sql, *values)
        conn.commit()
        cur.execute("SELECT id, name, unit_price, stock, image, category, description FROM Products WHERE id = ?", product_id)
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Product not found"}), 404
        return jsonify(row_to_dict(cur, row))
    except Exception:
        logging.exception("update_product failed")
        return jsonify({"error":"failed"}), 500

@app.route('/api/inventory/api/products/<int:product_id>/', methods=['DELETE'])
def delete_product(product_id):
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("DELETE FROM Products WHERE id = ?", product_id)
        conn.commit()
        return ("", 204)
    except Exception:
        logging.exception("delete_product failed")
        return jsonify({"error":"failed"}), 500

# Raw materials update/delete
@app.route('/api/inventory/api/raw-materials/<int:raw_id>/', methods=['PUT'])
def update_raw_material(raw_id):
    data = request.get_json() or {}
    fields = []
    values = []
    allowed = ['name', 'unit', 'stock', 'cost']
    for k in allowed:
        if k in data:
            fields.append(f"{k} = ?")
            values.append(data[k])
    if not fields:
        return jsonify({"error":"No fields to update"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        sql = f"UPDATE RawMaterials SET {', '.join(fields)} WHERE id = ?"
        values.append(raw_id)
        cur.execute(sql, *values)
        conn.commit()
        cur.execute("SELECT id, name, unit, stock, cost FROM RawMaterials WHERE id = ?", raw_id)
        row = cur.fetchone()
        if not row:
            return jsonify({"error":"Raw material not found"}), 404
        return jsonify(row_to_dict(cur, row))
    except Exception:
        logging.exception("update_raw_material failed")
        return jsonify({"error":"failed"}), 500

@app.route('/api/inventory/api/raw-materials/<int:raw_id>/', methods=['DELETE'])
def delete_raw_material(raw_id):
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("DELETE FROM RawMaterials WHERE id = ?", raw_id)
        conn.commit()
        return ("", 204)
    except Exception:
        logging.exception("delete_raw_material failed")
        return jsonify({"error":"failed"}), 500

# --- RAW MATERIALS ---
@app.route('/api/inventory/api/raw-materials/', methods=['GET'])
def get_raw_materials():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, name, unit, stock, cost FROM RawMaterials ORDER BY id DESC")
        rows = cur.fetchall()
        return jsonify([row_to_dict(cur, r) for r in rows])
    except Exception:
        logging.exception("get_raw_materials failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/raw-materials/', methods=['POST'])
def add_raw_material():
    data = request.get_json() or {}
    name = data.get('name')
    unit = data.get('unit', '')
    stock = data.get('stock', 0)
    cost = data.get('cost', 0)
    if not name:
        return jsonify({"error":"name required"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO RawMaterials (name, unit, stock, cost) VALUES (?, ?, ?, ?)", name, unit, stock, cost)
        conn.commit()
        cur.execute("SELECT TOP 1 id, name, unit, stock, cost FROM RawMaterials ORDER BY id DESC")
        return jsonify(row_to_dict(cur, cur.fetchone())), 201
    except Exception:
        logging.exception("add_raw_material failed")
        return jsonify({"error":"failed"}), 500

# --- RECIPES ---
@app.route('/api/inventory/api/recipes/', methods=['GET'])
def get_recipes():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, product_id, product_name, chef_name, prep_time, notes FROM Recipes ORDER BY id DESC")
        recipes = []
        for r in cur.fetchall():
            rec = row_to_dict(cur, r)
            # ingredients
            cur.execute("SELECT ri.raw_material_id, rm.name as raw_name, ri.quantity FROM RecipeIngredients ri LEFT JOIN RawMaterials rm ON ri.raw_material_id=rm.id WHERE ri.recipe_id = ?", rec['id'])
            rec['ingredients'] = [dict(raw_material_id=row[0], raw_name=row[1], quantity=float(row[2])) for row in cur.fetchall()]
            recipes.append(rec)
        return jsonify(recipes)
    except Exception:
        logging.exception("get_recipes failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/recipes/', methods=['POST'])
def add_recipe():
    """
    Expected JSON:
    {
      product_id: int (optional),
      product_name: str,
      chef_name: str,
      prep_time: int (minutes),
      notes: str,
      ingredients: [ { raw_material_id: int|null, raw_name: str, quantity: number, unit: str }, ... ]
    }
    """
    data = request.get_json() or {}
    product_id = data.get('product_id')
    product_name = data.get('product_name')
    chef_name = data.get('chef_name')
    prep_time = data.get('prep_time')
    notes = data.get('notes')
    ingredients = data.get('ingredients', [])

    if not product_name and not product_id:
        return jsonify({"error": "product_name or product_id required"}), 400

    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Insert recipe and return inserted id in same statement
        cur.execute("""
            INSERT INTO Recipes (product_id, product_name, chef_name, prep_time, notes)
            OUTPUT INSERTED.id
            VALUES (?, ?, ?, ?, ?)
        """, product_id, product_name, chef_name, prep_time, notes)
        row = cur.fetchone()
        if not row or row[0] is None:
            raise Exception("No se pudo obtener el ID de la receta insertada")
        rid = int(row[0])

        # Insert ingredients (if raw_material_id provided use it, otherwise find or create RawMaterials)
        for ing in ingredients:
            raw_id = ing.get('raw_material_id')
            try:
                qty = float(ing.get('quantity') or 0)
            except Exception:
                qty = 0.0

            if raw_id:
                cur.execute(
                    "INSERT INTO RecipeIngredients (recipe_id, raw_material_id, quantity) VALUES (?, ?, ?)",
                    rid, raw_id, qty
                )
            else:
                raw_name = (ing.get('raw_name') or '').strip()
                unit = ing.get('unit') or ''
                if not raw_name:
                    continue
                # try find existing raw material by name+unit
                cur.execute("SELECT TOP 1 id FROM RawMaterials WHERE name = ? AND unit = ?", raw_name, unit)
                rm = cur.fetchone()
                if rm and rm[0] is not None:
                    rm_id = int(rm[0])
                else:
                    # create minimal raw material record
                    cur.execute("INSERT INTO RawMaterials (name, unit, stock, cost) VALUES (?, ?, 0, 0)", raw_name, unit)
                    cur.execute("SELECT TOP 1 id FROM RawMaterials WHERE name = ? AND unit = ? ORDER BY id DESC", raw_name, unit)
                    rm_row = cur.fetchone()
                    rm_id = int(rm_row[0]) if rm_row and rm_row[0] is not None else None

                if rm_id:
                    cur.execute(
                        "INSERT INTO RecipeIngredients (recipe_id, raw_material_id, quantity) VALUES (?, ?, ?)",
                        rid, rm_id, qty
                    )

        conn.commit()
        return jsonify({"ok": True, "id": rid}), 201

    except Exception:
        logging.exception("add_recipe failed")
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"error": "add_recipe failed"}), 500

# --- INVENTORY MOVEMENTS ---
@app.route('/api/inventory/api/inventory-movements/', methods=['GET'])
def get_inventory_movements():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, movement_date, type, entity, entity_id, entity_name, quantity, resulting_stock FROM InventoryMovements ORDER BY movement_date DESC")
        rows = cur.fetchall()
        result = []
        cols = [c[0] for c in cur.description]
        for r in rows:
            item = dict(zip(cols, r))
            # ensure datetime is serializable
            if item.get('movement_date') is not None and hasattr(item.get('movement_date'), 'isoformat'):
                item['movement_date'] = item['movement_date'].isoformat()
            result.append(item)
        return jsonify(result), 200
    except Exception:
        logging.exception("get_inventory_movements failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/orders/', methods=['GET'])
def get_orders():
    """
    Optional query params:
      - status: pending|preparing|delivered|cancelled
      - date: YYYY-MM-DD (filter by created_at date)
    """
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        status = (request.args.get('status') or '').strip().lower()
        date_filter = (request.args.get('date') or '').strip()

        # build base query with joins
        sql = """
            SELECT
              o.id as order_id,
              o.customer_name,
              o.phone,
              o.address,
              o.status,
              o.total,
              o.created_at,
              oi.product_id,
              oi.quantity,
              oi.price,
              p.name as product_name
            FROM Orders o
            LEFT JOIN OrderItems oi ON oi.order_id = o.id
            LEFT JOIN Products p ON p.id = oi.product_id
        """
        wheres = []
        params = []

        if status:
            wheres.append("LOWER(o.status) = ?")
            params.append(status)
        if date_filter:
            # compare dates (SQL Server)
            wheres.append("CONVERT(date, o.created_at) = ?")
            params.append(date_filter)

        if wheres:
            sql += " WHERE " + " AND ".join(wheres)

        sql += " ORDER BY o.created_at DESC, oi.id ASC"

        cur.execute(sql, *params)
        rows = cur.fetchall()
        orders_map = {}
        desc_cols = [c[0] for c in cur.description]
        for r in rows:
            row = dict(zip(desc_cols, r))
            oid = row.get('order_id')
            if oid is None:
                continue
            if oid not in orders_map:
                created_at = row.get('created_at')
                created_iso = created_at.isoformat() if hasattr(created_at, 'isoformat') else created_at
                orders_map[oid] = {
                    'id': oid,
                    'customer_name': row.get('customer_name'),
                    'phone': row.get('phone'),
                    'address': row.get('address'),
                    'status': row.get('status'),
                    'total': float(row.get('total') or 0),
                    'created_at': created_iso,
                    'items': []
                }
            if row.get('product_id') is not None:
                orders_map[oid]['items'].append({
                    'product_id': int(row.get('product_id')),
                    'product': row.get('product_name') or row.get('product_id'),
                    'quantity': int(row.get('quantity')) if row.get('quantity') is not None else 0,
                    'price': float(row.get('price')) if row.get('price') is not None else 0.0
                })
        result = list(orders_map.values())
        return jsonify(result), 200
    except Exception:
        logging.exception("get_orders failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/orders/<int:order_id>/status/', methods=['PUT'])
def update_order_status(order_id):
    """
    Body: { "status": "preparing"|"delivered"|"cancelled" }
    Will update order.status and optionally create an inventory movement for cancel.
    """
    data = request.get_json() or {}
    new_status = (data.get('status') or '').strip().lower()
    if new_status not in ('pending', 'preparing', 'delivered', 'cancelled'):
        return jsonify({"error":"invalid status"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("UPDATE Orders SET status = ? WHERE id = ?", new_status, order_id)
        conn.commit()
        # if cancelled, optionally restore stocks (best-effort)
        if new_status == 'cancelled':
            # get items and restore stock
            cur.execute("SELECT product_id, quantity FROM OrderItems WHERE order_id = ?", order_id)
            items = cur.fetchall()
            for it in items:
                try:
                    pid = it[0]; qty = int(it[1] or 0)
                    cur.execute("UPDATE Products SET stock = ISNULL(stock,0) + ? WHERE id = ?", qty, pid)
                    # record inventory movement
                    cur.execute("INSERT INTO InventoryMovements (type, entity, entity_id, entity_name, quantity, resulting_stock, movement_date) SELECT ?, 'product', ?, p.name, ?, ISNULL(p.stock,0), ? FROM Products p WHERE p.id = ?", 'restock_cancel', order_id, qty, datetime.utcnow(), pid)
                except Exception:
                    logging.exception("failed restoring stock for cancelled order")
            conn.commit()
        return jsonify({"ok": True}), 200
    except Exception:
        logging.exception("update_order_status failed")
        try: conn.rollback()
        except: pass
        return jsonify({"error":"failed"}), 500

# --- Reconciliations API (Daily cuadres) ---
@app.route('/api/inventory/api/reconciliations/', methods=['GET'])
def get_reconciliations():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, recon_date, cash, card, other_income, raw_material_cost, expenses, notes, created_at FROM DailyReconciliations ORDER BY recon_date DESC")
        rows = cur.fetchall()
        result = []
        cols = [c[0] for c in cur.description]
        for r in rows:
            item = dict(zip(cols, r))
            if item.get('created_at') is not None and hasattr(item.get('created_at'), 'isoformat'):
                item['created_at'] = item['created_at'].isoformat()
            result.append(item)
        return jsonify(result), 200
    except Exception:
        logging.exception("get_reconciliations failed")
        return jsonify([]), 500

@app.route('/api/inventory/api/reconciliations/', methods=['POST'])
def post_reconciliation():
    data = request.get_json() or {}
    recon_date = data.get('recon_date')
    cash = float(data.get('cash') or 0)
    card = float(data.get('card') or 0)
    other_income = float(data.get('other_income') or 0)
    raw_material_cost = float(data.get('raw_material_cost') or 0)
    expenses = float(data.get('expenses') or 0)
    notes = data.get('notes')
    if not recon_date:
        return jsonify({"error":"recon_date required"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO DailyReconciliations (recon_date, cash, card, other_income, raw_material_cost, expenses, notes) VALUES (?,?,?,?,?,?,?)",
                    recon_date, cash, card, other_income, raw_material_cost, expenses, notes)
        conn.commit()
        return jsonify({"ok": True}), 201
    except Exception:
        logging.exception("post_reconciliation failed")
        try: conn.rollback()
        except: pass
        return jsonify({"error":"failed"}), 500

# --- Reports summary (minimal: revenue today + cancelled today) ---
@app.route('/api/inventory/api/reports/summary/', methods=['GET'])
def reports_summary():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        today = date.today().isoformat()
        # revenue today
        cur.execute("SELECT SUM(ISNULL(total,0)) FROM Orders WHERE CONVERT(date, created_at) = ?", today)
        row = cur.fetchone()
        revenue_today = float(row[0] or 0) if row else 0.0
        # cancelled today
        cur.execute("SELECT COUNT(*) FROM Orders WHERE LOWER(ISNULL(status,'pending')) = 'cancelled' AND CONVERT(date, created_at) = ?", today)
        row = cur.fetchone()
        cancelled_today = int(row[0] or 0) if row else 0
        return jsonify({
            "revenue_today": round(revenue_today,2),
            "cancelled_today": cancelled_today
        }), 200
    except Exception:
        logging.exception("reports_summary failed")
        return jsonify({}), 500
@app.route('/api/inventory/api/orders/', methods=['POST'])
def create_order():
    """
    Espera JSON:
    {
      "customer_name": "Juan",
      "phone": "099999999", 
      "address": "Calle Falsa 123",
      "items": [
        { "product_id": 1, "quantity": 2, "price": 5.50 },
        { "product_id": 2, "quantity": 1, "price": 3.75 }
      ]
    }
    """
    data = request.get_json() or {}
    customer_name = data.get('customer_name')
    phone = data.get('phone')
    address = data.get('address')
    items = data.get('items', [])

    if not customer_name or not address or not items:
        return jsonify({"error": "customer_name, address y items son requeridos"}), 400

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Calcular total
        total = sum(float(it.get('price',0)) * int(it.get('quantity',0)) for it in items)
        
        # SOLUCIÓN DEFINITIVA: Usar @@IDENTITY en lugar de SCOPE_IDENTITY()
        cur.execute("""
            INSERT INTO Orders (customer_name, phone, address, total)
            VALUES (?, ?, ?, ?)
        """, customer_name, phone, address, total)
        
        # Obtener el ID insertado
        cur.execute("SELECT @@IDENTITY")
        order_row = cur.fetchone()
        if not order_row or order_row[0] is None:
            # Fallback: buscar el último ID manualmente
            cur.execute("SELECT TOP 1 id FROM Orders ORDER BY id DESC")
            order_row = cur.fetchone()
            if not order_row or order_row[0] is None:
                raise Exception("No se pudo obtener el ID del pedido después de insertar")
        
        order_id = int(order_row[0])

        # Insertar items
        for it in items:
            pid = it.get('product_id')
            qty = int(it.get('quantity',0))
            price = float(it.get('price',0))
            if pid and qty > 0:
                cur.execute("INSERT INTO OrderItems (order_id, product_id, quantity, price) VALUES (?, ?, ?, ?)",
                            order_id, pid, qty, price)
                # Descontar stock
                cur.execute("UPDATE Products SET stock = ISNULL(stock,0) - ? WHERE id = ?", qty, pid)

        conn.commit()
        return jsonify({"ok": True, "order_id": order_id}), 201

    except Exception as e:
        logging.exception("create_order failed")
        if conn:
            try: 
                conn.rollback()
            except: 
                pass
        return jsonify({"error": f"create_order failed: {str(e)}"}), 500
    finally:
        if conn:
            try: 
                conn.close()
            except: 
                pass
from datetime import timedelta

@app.route('/api/inventory/api/orders/stats/', methods=['GET'])
def get_order_stats():
    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Pedidos que no estén cancelados
        cur.execute("""
            SELECT id, status, total, created_at
            FROM Orders
            WHERE LOWER(ISNULL(status,'pending')) != 'cancelled'
            ORDER BY created_at ASC
        """)
        rows = cur.fetchall()
        cols = [c[0] for c in cur.description]
        orders = [dict(zip(cols, r)) for r in rows]

        if not orders:
            return jsonify({
                "total_orders": 0,
                "pending_orders": 0,
                "delivered_orders": 0,
                "total_revenue": 0,
                "start_period": None,
                "end_period": None,
                "orders_in_period": 0
            })

        # Primer pedido de hoy
        today_str = datetime.today().strftime("%Y-%m-%d")
        today_orders = [o for o in orders if o['created_at'].strftime("%Y-%m-%d") == today_str]

        if not today_orders:
            return jsonify({
                "total_orders": len(orders),
                "pending_orders": len([o for o in orders if o['status'].lower() == 'pending']),
                "delivered_orders": len([o for o in orders if o['status'].lower() == 'delivered']),
                "total_revenue": 0,
                "start_period": None,
                "end_period": None,
                "orders_in_period": 0
            })

        first_order = min(today_orders, key=lambda x: x['created_at'])
        start_period = first_order['created_at']
        end_period = start_period + timedelta(hours=12)

        # Pedidos dentro del período de 12 horas
        period_orders = [o for o in today_orders if start_period <= o['created_at'] <= end_period]

        total_orders = len(orders)
        pending_orders = len([o for o in orders if o['status'].lower() == 'pending'])
        delivered_orders = len([o for o in orders if o['status'].lower() == 'delivered'])
        total_revenue = sum(float(o['total'] or 0) for o in period_orders)

        return jsonify({
            "total_orders": total_orders,
            "pending_orders": pending_orders,
            "delivered_orders": delivered_orders,
            "total_revenue": round(total_revenue, 2),
            "start_period": start_period.isoformat(),
            "end_period": end_period.isoformat(),
            "orders_in_period": len(period_orders)
        })
    except Exception:
        logging.exception("get_order_stats failed")
        return jsonify({"error": "Error obteniendo estadísticas"}), 500

@app.route('/')
def serve_inventory_page():
    try:
        inventory_path = os.path.join(os.getcwd(), 'inventory.html')
        logging.info(f"serve_inventory_page - looking for {inventory_path}")
        if os.path.exists(inventory_path):
            return send_from_directory('.', 'inventory.html')
        logging.warning("inventory.html not found in working directory.")
        return Response(
            "<h3>inventory.html not found in application directory.</h3>"
            f"<p>Expected: {inventory_path}</p>", status=404, mimetype='text/html'
        )
    except Exception:
        logging.exception("serve_inventory_page failed")
        return Response("<h3>Error al servir inventory.html</h3>", status=500, mimetype='text/html')

if __name__ == '__main__':
    try:
        initialize_database()
    except Exception:
        logging.exception("initialize_database failed during startup")
    try:
        cwd = os.getcwd()
        logging.info(f"Working directory: {cwd}")
        files = os.listdir(cwd)
        logging.info("Files in working directory: " + ", ".join(files))
    except Exception:
        logging.exception("Failed to list working directory")
    logging.info("Starting Flask server on http://127.0.0.1:5000")
    app.run(host='0.0.0.0', port=5000, debug=True)
