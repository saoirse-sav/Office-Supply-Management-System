import os
import math
from datetime import date
from flask import Flask, render_template, render_template_string, request, redirect, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash
from db import get_connection

app = Flask(__name__)
# Render sets RENDER=true on its servers. There the secret key must come from the environment,
# because the built-in dev key is public and would let anyone forge a login session.
ON_RENDER = bool(os.environ.get('RENDER'))
app.secret_key = os.environ.get('OSMS_SECRET_KEY') or ('' if ON_RENDER else 'dev-only-key-change-before-deployment')
if not app.secret_key:
    raise RuntimeError('Set the OSMS_SECRET_KEY environment variable (a long random text) before running on Render.')
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = ON_RENDER  # Render serves the site over HTTPS


def render_error_page(code, title, message, status):
    destination = '/login' if 'user_id' not in session else '/'
    link_label = 'Go to Login' if 'user_id' not in session else 'Back to Dashboard'
    page = '''
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>{{ code }} - {{ title }} | OSMS</title>
        <style>
            *{box-sizing:border-box}body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;background:#FBF8F1;color:#2C2C2A;font-family:Arial,sans-serif}
            .error-card{width:100%;max-width:520px;padding:40px 32px;background:#fff;border:1px solid #e8e3d8;border-radius:16px;text-align:center;box-shadow:0 12px 35px rgba(0,0,0,.06)}
            .code{font-size:48px;font-weight:800;color:#2D4739;margin:0 0 12px}.title{font-size:22px;margin:0 0 12px}.message{font-size:15px;line-height:1.7;color:#666;margin:0 0 26px}
            a{display:inline-block;padding:12px 20px;border-radius:8px;background:#2D4739;color:#fff;text-decoration:none;font-weight:600}a:hover{background:#23392e}
        </style>
    </head>
    <body><main class="error-card"><p class="code">{{ code }}</p><h1 class="title">{{ title }}</h1><p class="message">{{ message }}</p><a href="{{ destination }}">{{ link_label }}</a></main></body>
    </html>
    '''
    return render_template_string(page, code=code, title=title, message=message, destination=destination, link_label=link_label), status


@app.errorhandler(404)
def handle_not_found(error):
    return render_error_page(404, 'Page or record not found', 'The page or record you are looking for does not exist, may have been removed, or the address may be incorrect.', 404)


@app.errorhandler(403)
def handle_forbidden(error):
    return render_error_page(403, 'Access denied', 'You do not have permission to access this page or perform this action. If you believe this is a mistake, contact your system administrator.', 403)


@app.errorhandler(500)
def handle_internal_error(error):
    original = getattr(error, 'original_exception', None)
    if original:
        app.logger.error('Internal server error on %s: %s', request.path, original)
    else:
        app.logger.error('Internal server error on %s', request.path)
    return render_error_page(500, 'Something went wrong', 'OSMS could not complete your request. Please try again. If the problem continues, contact your system administrator.', 500)


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error, HTTPException):
        return error
    app.logger.exception('Unhandled application error on %s', request.path)
    error_name = type(error).__name__.lower()
    error_module = type(error).__module__.lower()
    if any(name in error_name for name in ('database', 'operational', 'integrity', 'interface', 'programming')) or any(name in error_module for name in ('mysql', 'pymysql', 'mariadb')):
        message = 'A database operation could not be completed. Please try again. If the problem continues, contact your system administrator.'
        return render_error_page(500, 'Database error', message, 500)
    return render_error_page(500, 'Something went wrong', 'OSMS could not complete your request. Please try again. If the problem continues, contact your system administrator.', 500)


def is_valid_date(value):
    try:
        return date.fromisoformat(str(value)).isoformat() == str(value)
    except (ValueError, TypeError):
        return False


def is_valid_contact_number(value):
    # Contact numbers may only have digits and the usual phone symbols (no letters)
    return all(ch in '0123456789+-() ' for ch in value)


def write_audit_log(cursor, action, table_name=None, record_id=None, details=None, user_id=None):
    if user_id is None:
        user_id = session.get('user_id')
    cursor.execute(
        'INSERT INTO audit_logs (user_id, action, table_name, record_id, details) VALUES (%s, %s, %s, %s, %s)',
        (user_id, action, table_name, record_id, details)
    )

def get_number(cursor, query):
    # Runs a query that returns one number called n
    cursor.execute(query)
    return int(cursor.fetchone()['n'])


def get_chart_data(cursor, query):
    # Runs a query that returns chart_label and chart_value, and splits them into two lists
    cursor.execute(query)
    rows = cursor.fetchall()
    return [str(row['chart_label']) for row in rows], [int(row['chart_value']) for row in rows]


@app.route('/')
def home():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    total_supplies = get_number(cursor, 'SELECT COUNT(*) AS n FROM supplies')
    active_suppliers = get_number(cursor, 'SELECT COUNT(*) AS n FROM suppliers WHERE status = "Active"')
    pending_requests = get_number(cursor, 'SELECT COUNT(*) AS n FROM supply_requests WHERE status IN ("Submitted", "Under Review", "For Approval")')
    for_approval = get_number(cursor, 'SELECT COUNT(*) AS n FROM supply_requests WHERE status = "For Approval"')
    issued_this_month = get_number(cursor, 'SELECT COALESCE(SUM(issuance_items.issued_qty), 0) AS n FROM issuance_items JOIN issuances ON issuance_items.issuance_id = issuances.issuance_id WHERE YEAR(issuances.issuance_date) = YEAR(CURDATE()) AND MONTH(issuances.issuance_date) = MONTH(CURDATE())')
    low_stock = get_number(cursor, 'SELECT COUNT(*) AS n FROM supplies LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id WHERE supplies.status = "Active" AND COALESCE(inventory.current_stock, 0) > 0 AND COALESCE(inventory.current_stock, 0) <= supplies.reorder_level')
    out_of_stock = get_number(cursor, 'SELECT COUNT(*) AS n FROM supplies LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id WHERE supplies.status = "Active" AND COALESCE(inventory.current_stock, 0) = 0')
    category_labels, category_values = get_chart_data(cursor, 'SELECT COALESCE(supply_categories.category_name, "Uncategorized") AS chart_label, COUNT(*) AS chart_value FROM supplies LEFT JOIN supply_categories ON supplies.category_id = supply_categories.category_id GROUP BY supply_categories.category_name ORDER BY chart_value DESC')
    department_labels, department_values = get_chart_data(cursor, 'SELECT COALESCE(departments.department_name, "No department") AS chart_label, COUNT(*) AS chart_value FROM supply_requests LEFT JOIN departments ON supply_requests.department_id = departments.department_id GROUP BY departments.department_name ORDER BY chart_value DESC')
    monthly_labels, monthly_values = get_chart_data(cursor, 'SELECT CONCAT(YEAR(issuances.issuance_date), "-", LPAD(MONTH(issuances.issuance_date), 2, "0")) AS chart_label, SUM(issuance_items.issued_qty) AS chart_value FROM issuance_items JOIN issuances ON issuance_items.issuance_id = issuances.issuance_id WHERE issuances.issuance_date >= DATE_SUB(CURDATE(), INTERVAL 6 MONTH) GROUP BY chart_label ORDER BY chart_label')
    requested_labels, requested_values = get_chart_data(cursor, 'SELECT supplies.supply_name AS chart_label, SUM(request_items.requested_qty) AS chart_value FROM request_items JOIN supply_requests ON request_items.request_id = supply_requests.request_id JOIN supplies ON request_items.supply_id = supplies.supply_id WHERE supply_requests.status <> "Draft" GROUP BY supplies.supply_id, supplies.supply_name ORDER BY chart_value DESC LIMIT 5')
    issued_labels, issued_values = get_chart_data(cursor, 'SELECT supplies.supply_name AS chart_label, SUM(issuance_items.issued_qty) AS chart_value FROM issuance_items JOIN supplies ON issuance_items.supply_id = supplies.supply_id GROUP BY supplies.supply_id, supplies.supply_name ORDER BY chart_value DESC LIMIT 5')
    cursor.execute('SELECT CONCAT(YEAR(created_at), "-", LPAD(MONTH(created_at), 2, "0")) AS chart_label, SUM(CASE WHEN transaction_type = "Stock In" THEN quantity ELSE 0 END) AS stock_in, SUM(CASE WHEN transaction_type = "Issued" THEN ABS(quantity) ELSE 0 END) AS stock_out FROM inventory_transactions WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 6 MONTH) GROUP BY chart_label ORDER BY chart_label')
    movement_rows = cursor.fetchall()
    movement_labels = [row['chart_label'] for row in movement_rows]
    movement_in = [int(row['stock_in']) for row in movement_rows]
    movement_out = [int(row['stock_out']) for row in movement_rows]
    cursor.execute('SELECT supplies.supply_name, supplies.reorder_level, COALESCE(inventory.current_stock, 0) AS stock FROM supplies LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id WHERE supplies.status = "Active" AND COALESCE(inventory.current_stock, 0) <= supplies.reorder_level ORDER BY COALESCE(inventory.current_stock, 0), supplies.supply_name LIMIT 8')
    low_rows = cursor.fetchall()
    low_labels = [row['supply_name'] for row in low_rows]
    low_stock_values = [int(row['stock']) for row in low_rows]
    low_reorder_values = [int(row['reorder_level']) for row in low_rows]
    conn.close()
    return render_template('index.html', total_supplies=total_supplies, active_suppliers=active_suppliers, pending_requests=pending_requests, for_approval=for_approval, issued_this_month=issued_this_month, low_stock=low_stock, out_of_stock=out_of_stock, category_labels=category_labels, category_values=category_values, department_labels=department_labels, department_values=department_values, monthly_labels=monthly_labels, monthly_values=monthly_values, requested_labels=requested_labels, requested_values=requested_values, issued_labels=issued_labels, issued_values=issued_values, movement_labels=movement_labels, movement_in=movement_in, movement_out=movement_out, low_labels=low_labels, low_stock_values=low_stock_values, low_reorder_values=low_reorder_values)

@app.route('/categories')
def categories():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    search = request.args.get('search', '') 
    if search: 
        cursor.execute('SELECT * FROM supply_categories WHERE category_name LIKE %s', ('%' + search + '%',)) 
    else: 
        cursor.execute('SELECT * FROM supply_categories')
    all_categories = cursor.fetchall()
    conn.close()
    return render_template('categories.html', categories=all_categories)

@app.route('/categories/add', methods=['GET', 'POST'])
def add_category(): 
    if request.method == 'POST': 
        name = request.form['category_name'] 
        description = request.form['description'] 
        conn = get_connection() 
        cursor = conn.cursor() 
        cursor.execute('INSERT INTO supply_categories (category_name, description) VALUES (%s, %s)', (name, description)) 
        category_id = cursor.lastrowid
        write_audit_log(cursor, 'Create Category', 'supply_categories', category_id, 'Created category: ' + name)
        conn.commit() 
        conn.close() 
        return redirect('/categories') 
    return render_template('add_category.html')

@app.route('/categories/edit/<int:category_id>', methods=['GET', 'POST'])
def edit_category(category_id): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    if request.method == 'POST': 
        name = request.form['category_name'] 
        description = request.form['description'] 
        cursor.execute('UPDATE supply_categories SET category_name=%s, description=%s WHERE category_id=%s', (name, description, category_id)) 
        write_audit_log(cursor, 'Update Category', 'supply_categories', category_id, 'Updated category: ' + name)
        conn.commit() 
        conn.close() 
        return redirect('/categories') 
    cursor.execute('SELECT * FROM supply_categories WHERE category_id=%s', (category_id,)) 
    category = cursor.fetchone() 
    conn.close() 
    return render_template('edit_category.html', category=category)

@app.route('/categories/delete/<int:category_id>') 
def delete_category(category_id): 
    conn = get_connection() 
    cursor = conn.cursor() 
    cursor.execute('DELETE FROM supply_categories WHERE category_id=%s', (category_id,)) 
    write_audit_log(cursor, 'Delete Category', 'supply_categories', category_id, 'Deleted category record.')
    conn.commit() 
    conn.close() 
    return redirect('/categories')

@app.route('/categories/toggle/<int:category_id>') 
def toggle_category(category_id): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT status FROM supply_categories WHERE category_id=%s', (category_id,)) 
    current = cursor.fetchone() 
    new_status = 'Inactive' if current['status'] == 'Active' else 'Active' 
    cursor.execute('UPDATE supply_categories SET status=%s WHERE category_id=%s', (new_status, category_id)) 
    conn.commit() 
    conn.close() 
    return redirect('/categories')

@app.route('/units') 
def units(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    search = request.args.get('search', '') 
    if search: 
        cursor.execute('SELECT * FROM units WHERE unit_name LIKE %s', ('%' + search + '%',)) 
    else: cursor.execute('SELECT * FROM units') 
    all_units = cursor.fetchall() 
    conn.close() 
    return render_template('units.html', units=all_units) 

@app.route('/units/add', methods=['GET', 'POST']) 
def add_unit(): 
    if request.method == 'POST': 
        name = request.form['unit_name'] 
        conn = get_connection() 
        cursor = conn.cursor() 
        cursor.execute('INSERT INTO units (unit_name) VALUES (%s)', (name,)) 
        unit_id = cursor.lastrowid
        write_audit_log(cursor, 'Create Unit', 'units', unit_id, 'Created unit: ' + name)
        conn.commit() 
        conn.close() 
        return redirect('/units')   
    return render_template('add_unit.html') 

@app.route('/units/edit/<int:unit_id>', methods=['GET', 'POST']) 
def edit_unit(unit_id): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    if request.method == 'POST': 
        name = request.form['unit_name'] 
        cursor.execute('UPDATE units SET unit_name=%s WHERE unit_id=%s', (name, unit_id)) 
        write_audit_log(cursor, 'Update Unit', 'units', unit_id, 'Updated unit: ' + name)
        conn.commit() 
        conn.close() 
        return redirect('/units') 
    cursor.execute('SELECT * FROM units WHERE unit_id=%s', (unit_id,)) 
    unit = cursor.fetchone() 
    conn.close() 
    return render_template('edit_unit.html', unit=unit) 

@app.route('/units/delete/<int:unit_id>') 
def delete_unit(unit_id): 
    conn = get_connection() 
    cursor = conn.cursor() 
    cursor.execute('DELETE FROM units WHERE unit_id=%s', (unit_id,)) 
    write_audit_log(cursor, 'Delete Unit', 'units', unit_id, 'Deleted unit record.')
    conn.commit() 
    conn.close() 
    return redirect('/units') 

@app.route('/units/toggle/<int:unit_id>') 
def toggle_unit(unit_id): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT status FROM units WHERE unit_id=%s', (unit_id,)) 
    current = cursor.fetchone() 
    new_status = 'Inactive' if current['status'] == 'Active' else 'Active' 
    cursor.execute('UPDATE units SET status=%s WHERE unit_id=%s', (new_status, unit_id)) 
    conn.commit() 
    conn.close() 
    return redirect('/units')

@app.route('/supplies')
def supplies():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    search = request.args.get('search', '')
    unit_filter = request.args.get('unit_id', '')
    status_filter = request.args.get('status', '')
    stock_filter = request.args.get('stock_level', '')
    query = 'SELECT supplies.*, supply_categories.category_name, units.unit_name, COALESCE(inventory.current_stock, 0) AS stock FROM supplies LEFT JOIN supply_categories ON supplies.category_id = supply_categories.category_id LEFT JOIN units ON supplies.unit_id = units.unit_id LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id'
    conditions = []
    params = []
    if search:
        conditions.append('(supplies.supply_code LIKE %s OR supplies.supply_name LIKE %s OR supply_categories.category_name LIKE %s OR supplies.brand LIKE %s)')
        search_term = '%' + search + '%'
        params.extend([search_term, search_term, search_term, search_term])
    if unit_filter:
        conditions.append('supplies.unit_id = %s')
        params.append(unit_filter)
    if status_filter:
        conditions.append('supplies.status = %s')
        params.append(status_filter)
    if stock_filter == 'out':
        conditions.append('COALESCE(inventory.current_stock, 0) = 0')
    elif stock_filter == 'low':
        conditions.append('(COALESCE(inventory.current_stock, 0) > 0 AND COALESCE(inventory.current_stock, 0) <= supplies.reorder_level)')
    elif stock_filter == 'available':
        conditions.append('(COALESCE(inventory.current_stock, 0) > 0 AND COALESCE(inventory.current_stock, 0) > supplies.reorder_level)')
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    cursor.execute(query, tuple(params))
    all_supplies = cursor.fetchall()
    cursor.execute('SELECT * FROM units ORDER BY unit_name')
    unit_list = cursor.fetchall()
    conn.close()
    return render_template('supplies.html', supplies=all_supplies, units=unit_list, selected_unit=unit_filter, selected_status=status_filter, selected_stock=stock_filter)

@app.route('/supplies/add', methods=['GET', 'POST'])
def add_supply():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        code = request.form.get('supply_code', '').strip()
        name = request.form.get('supply_name', '').strip()
        category_id = request.form.get('category_id', '').strip()
        description = request.form.get('description', '').strip()
        unit_id = request.form.get('unit_id', '').strip()
        brand = request.form.get('brand', '').strip()
        reorder_text = request.form.get('reorder_level', '').strip()
        maximum_text = request.form.get('maximum_stock', '').strip()
        cost_text = request.form.get('unit_cost', '').strip()
        try:
            reorder_level = int(reorder_text)
            maximum_stock = int(maximum_text)
            unit_cost = float(cost_text)
        except (ValueError, TypeError):
            error = 'Reorder Level and Maximum Stock must be whole numbers, and Unit Cost must be a valid number.'
        if error is None and (not code or not name or not category_id or not unit_id or not reorder_text or not maximum_text or not cost_text):
            error = 'Please complete all required fields.'
        elif error is None and (reorder_level < 0 or maximum_stock < 0 or unit_cost < 0 or not math.isfinite(unit_cost)):
            error = 'Reorder Level, Maximum Stock, and Unit Cost cannot be negative or invalid.'
        if error is None:
            cursor.execute('SELECT supply_id FROM supplies WHERE supply_code=%s', (code,))
            if cursor.fetchone():
                error = 'That supply code already exists. Please use a different code.'
        if error is None:
            cursor.execute('SELECT category_id FROM supply_categories WHERE category_id=%s', (category_id,))
            category = cursor.fetchone()
            cursor.execute('SELECT unit_id FROM units WHERE unit_id=%s', (unit_id,))
            unit = cursor.fetchone()
            if not category or not unit:
                error = 'Please select a valid category and unit.'
        if error is None:
            cursor.execute('INSERT INTO supplies (supply_code, supply_name, category_id, description, unit_id, brand, reorder_level, maximum_stock, unit_cost) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)', (code, name, category_id, description, unit_id, brand, reorder_level, maximum_stock, unit_cost))
            supply_id = cursor.lastrowid
            write_audit_log(cursor, 'Create Supply', 'supplies', supply_id, 'Created supply: ' + name + ' (' + code + ').')
            conn.commit()
            conn.close()
            return redirect('/supplies')
    cursor.execute('SELECT * FROM supply_categories')
    category_list = cursor.fetchall()
    cursor.execute('SELECT * FROM units')
    unit_list = cursor.fetchall()
    conn.close()
    return render_template('add_supply.html', categories=category_list, units=unit_list, error=error)


@app.route('/supplies/edit/<int:supply_id>', methods=['GET','POST'])
def edit_supply(supply_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT * FROM supplies WHERE supply_id=%s', (supply_id,))
    supply = cursor.fetchone()
    if not supply:
        conn.close()
        return render_error_page(404, 'Supply not found', 'The supply record may have been deleted or the link may be incorrect.', 404)[0], 404
    if request.method == 'POST':
        code = request.form.get('supply_code', '').strip()
        name = request.form.get('supply_name', '').strip()
        category_id = request.form.get('category_id', '').strip()
        description = request.form.get('description', '').strip()
        unit_id = request.form.get('unit_id', '').strip()
        brand = request.form.get('brand', '').strip()
        reorder_text = request.form.get('reorder_level', '').strip()
        maximum_text = request.form.get('maximum_stock', '').strip()
        cost_text = request.form.get('unit_cost', '').strip()
        try:
            reorder_level = int(reorder_text)
            maximum_stock = int(maximum_text)
            unit_cost = float(cost_text)
        except (ValueError, TypeError):
            error = 'Reorder Level and Maximum Stock must be whole numbers, and Unit Cost must be a valid number.'
        if error is None and (not code or not name or not category_id or not unit_id or not reorder_text or not maximum_text or not cost_text):
            error = 'Please complete all required fields.'
        elif error is None and (reorder_level < 0 or maximum_stock < 0 or unit_cost < 0 or not math.isfinite(unit_cost)):
            error = 'Reorder Level, Maximum Stock, and Unit Cost cannot be negative or invalid.'
        if error is None:
            cursor.execute('SELECT supply_id FROM supplies WHERE supply_code=%s AND supply_id<>%s', (code, supply_id))
            if cursor.fetchone():
                error = 'That supply code is already used by another supply.'
        if error is None:
            cursor.execute('SELECT category_id FROM supply_categories WHERE category_id=%s', (category_id,))
            category = cursor.fetchone()
            cursor.execute('SELECT unit_id FROM units WHERE unit_id=%s', (unit_id,))
            unit = cursor.fetchone()
            if not category or not unit:
                error = 'Please select a valid category and unit.'
        if error is None:
            cursor.execute('UPDATE supplies SET supply_code=%s, supply_name=%s, category_id=%s, description=%s, unit_id=%s, brand=%s, reorder_level=%s, maximum_stock=%s, unit_cost=%s WHERE supply_id=%s', (code, name, category_id, description, unit_id, brand, reorder_level, maximum_stock, unit_cost, supply_id))
            write_audit_log(cursor, 'Update Supply', 'supplies', supply_id, 'Updated supply: ' + name + ' (' + code + ').')
            conn.commit()
            conn.close()
            return redirect('/supplies')
    cursor.execute('SELECT * FROM supply_categories')
    category_list = cursor.fetchall()
    cursor.execute('SELECT * FROM units')
    unit_list = cursor.fetchall()
    conn.close()
    return render_template('edit_supply.html', supply=supply, categories=category_list, units=unit_list, error=error)

@app.route('/supplies/delete/<int:supply_id>')
def delete_supply(supply_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supply_name, supply_code FROM supplies WHERE supply_id=%s', (supply_id,))
    supply = cursor.fetchone()
    cursor.execute('DELETE FROM supplies WHERE supply_id=%s',(supply_id,))
    if supply:
        write_audit_log(cursor, 'Delete Supply', 'supplies', supply_id, 'Deleted supply: ' + supply['supply_name'] + ' (' + supply['supply_code'] + ').')
    conn.commit()
    conn.close()
    return redirect('/supplies')

@app.route('/supplies/profile/<int:supply_id>')
def supply_profile(supply_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supplies.*, supply_categories.category_name, units.unit_name FROM supplies LEFT JOIN supply_categories ON supplies.category_id = supply_categories.category_id LEFT JOIN units ON supplies.unit_id = units.unit_id WHERE supplies.supply_id=%s', (supply_id,))
    supply = cursor.fetchone()
    cursor.execute('SELECT suppliers.supplier_id, suppliers.supplier_code, suppliers.supplier_name, suppliers.contact_person, suppliers.contact_number, suppliers.status FROM suppliers JOIN supplier_supplies ON suppliers.supplier_id = supplier_supplies.supplier_id WHERE supplier_supplies.supply_id=%s', (supply_id,))
    offered_by = cursor.fetchall()
    cursor.execute('SELECT * FROM inventory WHERE supply_id=%s', (supply_id,))
    current_inventory = cursor.fetchone()
    cursor.execute('SELECT * FROM inventory_transactions WHERE supply_id=%s AND transaction_type="Stock In" ORDER BY transaction_id DESC', (supply_id,))
    stock_in_history = cursor.fetchall()
    cursor.execute('SELECT inventory_transactions.*, issuances.issuance_number FROM inventory_transactions LEFT JOIN issuances ON inventory_transactions.reference_id = issuances.issuance_id WHERE inventory_transactions.supply_id=%s AND inventory_transactions.transaction_type="Issued" ORDER BY inventory_transactions.transaction_id DESC', (supply_id,))
    stock_out_history = cursor.fetchall()
    cursor.execute('SELECT supply_requests.request_number, supply_requests.request_date, supply_requests.status, employees.first_name, employees.last_name, request_items.requested_qty, request_items.approved_qty, request_items.issued_qty FROM request_items JOIN supply_requests ON request_items.request_id = supply_requests.request_id LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id WHERE request_items.supply_id=%s ORDER BY supply_requests.request_id DESC', (supply_id,))
    request_history = cursor.fetchall()
    cursor.execute('SELECT issuances.issuance_id, issuances.issuance_number, issuances.issuance_date, issuances.issued_by, supply_requests.request_number, issuance_items.issued_qty FROM issuance_items JOIN issuances ON issuance_items.issuance_id = issuances.issuance_id JOIN supply_requests ON issuances.request_id = supply_requests.request_id WHERE issuance_items.supply_id=%s ORDER BY issuances.issuance_id DESC', (supply_id,))
    issuance_history = cursor.fetchall()
    conn.close()
    return render_template('supply_profile.html', supply=supply, offered_by=offered_by, current_inventory=current_inventory, stock_in_history=stock_in_history, stock_out_history=stock_out_history, request_history=request_history, issuance_history=issuance_history)

@app.route('/suppliers') 
def suppliers():    
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    search = request.args.get('search', '') 
    if search: 
        cursor.execute('SELECT * FROM suppliers WHERE supplier_name LIKE %s OR supplier_code LIKE %s OR contact_person LIKE %s', ('%' + search + '%', '%' + search + '%', '%' + search + '%')) 
    else: 
        cursor.execute('SELECT * FROM suppliers')
    all_suppliers = cursor.fetchall() 
    conn.close() 
    return render_template('suppliers.html', suppliers=all_suppliers) 

@app.route('/suppliers/add', methods=['GET', 'POST']) 
def add_supplier():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        code = request.form.get('supplier_code', '').strip()
        name = request.form.get('supplier_name', '').strip()
        contact_person = request.form.get('contact_person', '').strip()
        address = request.form.get('address', '').strip()
        email = request.form.get('email', '').strip()
        contact_number = request.form.get('contact_number', '').strip()
        tax_info = request.form.get('tax_info', '').strip()
        if not code or not name:
            error = 'Supplier Code and Supplier Name are required.'
        if error is None and not is_valid_contact_number(contact_number):
            error = 'Contact Number must contain numbers only (no letters).'
        if error is None:
            cursor.execute('SELECT supplier_id FROM suppliers WHERE supplier_code=%s', (code,))
            if cursor.fetchone():
                error = 'That supplier code already exists. Please use a different code.'
        if error is None:
            cursor.execute('INSERT INTO suppliers (supplier_code, supplier_name, contact_person, address, email, contact_number, tax_info) VALUES (%s, %s, %s, %s, %s, %s, %s)', (code, name, contact_person, address, email, contact_number, tax_info))
            supplier_id = cursor.lastrowid
            write_audit_log(cursor, 'Create Supplier', 'suppliers', supplier_id, 'Created supplier: ' + name)
            conn.commit()
            conn.close()
            return redirect('/suppliers')
    conn.close()
    return render_template('add_supplier.html', error=error)

@app.route('/suppliers/edit/<int:supplier_id>', methods=['GET', 'POST']) 
def edit_supplier(supplier_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT * FROM suppliers WHERE supplier_id=%s', (supplier_id,))
    supplier = cursor.fetchone()
    if not supplier:
        conn.close()
        return render_error_page(404, 'Supplier not found', 'The supplier record may have been deleted or the link may be incorrect.', 404)[0], 404
    error = None
    if request.method == 'POST':
        code = request.form.get('supplier_code', '').strip()
        name = request.form.get('supplier_name', '').strip()
        contact_person = request.form.get('contact_person', '').strip()
        address = request.form.get('address', '').strip()
        email = request.form.get('email', '').strip()
        contact_number = request.form.get('contact_number', '').strip()
        tax_info = request.form.get('tax_info', '').strip()
        if not code or not name:
            error = 'Supplier Code and Supplier Name are required.'
        if error is None and not is_valid_contact_number(contact_number):
            error = 'Contact Number must contain numbers only (no letters).'
        if error is None:
            cursor.execute('SELECT supplier_id FROM suppliers WHERE supplier_code=%s AND supplier_id<>%s', (code, supplier_id))
            if cursor.fetchone():
                error = 'That supplier code is already used by another supplier.'
        if error is None:
            cursor.execute('UPDATE suppliers SET supplier_code=%s, supplier_name=%s, contact_person=%s, address=%s, email=%s, contact_number=%s, tax_info=%s WHERE supplier_id=%s', (code, name, contact_person, address, email, contact_number, tax_info, supplier_id))
            write_audit_log(cursor, 'Update Supplier', 'suppliers', supplier_id, 'Updated supplier: ' + name)
            conn.commit()
            conn.close()
            return redirect('/suppliers')
    conn.close()
    return render_template('edit_supplier.html', supplier=supplier, error=error)

@app.route('/suppliers/toggle/<int:supplier_id>') 
def toggle_supplier(supplier_id): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT status FROM suppliers WHERE supplier_id=%s', (supplier_id,)) 
    current = cursor.fetchone() 
    new_status = 'Inactive' if current['status'] == 'Active' else 'Active' 
    cursor.execute('UPDATE suppliers SET status=%s WHERE supplier_id=%s', (new_status, supplier_id)) 
    conn.commit() 
    conn.close() 
    return redirect('/suppliers') 

@app.route('/suppliers/profile/<int:supplier_id>')
def supplier_profile(supplier_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT * FROM suppliers WHERE supplier_id=%s', (supplier_id,))
    supplier = cursor.fetchone()
    cursor.execute('SELECT supplies.* FROM supplies JOIN supplier_supplies ON supplies.supply_id = supplier_supplies.supply_id WHERE supplier_supplies.supplier_id=%s', (supplier_id,))
    assigned_supplies = cursor.fetchall()
    cursor.execute('SELECT supply_receipts.receipt_number, supply_receipts.delivery_date, supplies.supply_name, receipt_items.quantity, receipt_items.unit_cost, receipt_items.total_cost FROM receipt_items JOIN supply_receipts ON receipt_items.receipt_id = supply_receipts.receipt_id JOIN supplies ON receipt_items.supply_id = supplies.supply_id WHERE supply_receipts.supplier_id=%s ORDER BY supply_receipts.delivery_date DESC, supply_receipts.receipt_id DESC', (supplier_id,))
    purchases = cursor.fetchall()
    grand_total = sum(row['total_cost'] for row in purchases)
    conn.close()
    return render_template('supplier_profile.html', supplier=supplier, assigned_supplies=assigned_supplies, purchases=purchases, grand_total=grand_total)

@app.route('/suppliers/assign/<int:supplier_id>', methods=['GET', 'POST'])
def assign_supplies(supplier_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    if request.method == 'POST':
        selected_ids = request.form.getlist('supply_ids')
        cursor.execute('DELETE FROM supplier_supplies WHERE supplier_id=%s', (supplier_id,))
        for supply_id in selected_ids:
            cursor.execute('INSERT INTO supplier_supplies (supplier_id, supply_id) VALUES (%s, %s)', (supplier_id, supply_id))
        conn.commit()
        conn.close()
        return redirect('/suppliers/profile/' + str(supplier_id))
    cursor.execute('SELECT * FROM suppliers WHERE supplier_id=%s', (supplier_id,))
    supplier = cursor.fetchone()
    cursor.execute('SELECT * FROM supplies')
    all_supplies = cursor.fetchall()
    cursor.execute('SELECT supply_id FROM supplier_supplies WHERE supplier_id=%s', (supplier_id,))
    assigned_rows = cursor.fetchall()
    assigned_ids = [row['supply_id'] for row in assigned_rows]
    conn.close()
    return render_template('assign_supplies.html', supplier=supplier, supplies=all_supplies, assigned_ids=assigned_ids)

@app.route('/receipts') 
def receipts(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT supply_receipts.*, suppliers.supplier_name FROM supply_receipts LEFT JOIN suppliers ON supply_receipts.supplier_id = suppliers.supplier_id ORDER BY supply_receipts.receipt_id DESC') 
    all_receipts = cursor.fetchall() 
    conn.close() 
    return render_template('receipts.html', receipts=all_receipts)

@app.route('/receipts/items/<int:receipt_id>', methods=['GET', 'POST'])
def receipt_items(receipt_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT * FROM supply_receipts WHERE receipt_id=%s', (receipt_id,))
    receipt = cursor.fetchone()
    if not receipt:
        conn.close()
        return render_error_page(404, 'Receipt not found', 'The receipt record may have been deleted or the link may be incorrect.', 404)[0], 404
    if request.method == 'POST':
        supply_id = request.form.get('supply_id', '').strip()
        quantity_text = request.form.get('quantity', '').strip()
        cost_text = request.form.get('unit_cost', '').strip()
        batch_reference = request.form.get('batch_reference', '').strip()
        try:
            quantity = int(quantity_text)
            unit_cost = float(cost_text)
        except (ValueError, TypeError):
            quantity = None
            unit_cost = None
            error = 'Quantity must be a whole number and Unit Cost must be a valid number.'
        if error is None and (not supply_id or not quantity_text or not cost_text):
            error = 'Please complete all required receipt item fields.'
        elif error is None and quantity <= 0:
            error = 'Received quantity must be greater than zero.'
        elif error is None and (unit_cost < 0 or not math.isfinite(unit_cost)):
            error = 'Unit Cost cannot be negative or invalid.'
        if error is None:
            cursor.execute('SELECT supplies.supply_id FROM supplies JOIN supplier_supplies ON supplies.supply_id=supplier_supplies.supply_id WHERE supplies.supply_id=%s AND supplier_supplies.supplier_id=%s AND supplies.status="Active"', (supply_id, receipt['supplier_id']))
            valid_supply = cursor.fetchone()
            if not valid_supply:
                error = 'Please select an active supply assigned to this receipt supplier.'
        if error is None:
            total_cost = quantity * unit_cost
            cursor.execute('INSERT INTO receipt_items (receipt_id, supply_id, quantity, unit_cost, total_cost, batch_reference) VALUES (%s, %s, %s, %s, %s, %s)', (receipt_id, supply_id, quantity, unit_cost, total_cost, batch_reference))
            cursor.execute('SELECT current_stock FROM inventory WHERE supply_id=%s', (supply_id,))
            existing_inventory = cursor.fetchone()
            new_stock = (existing_inventory['current_stock'] if existing_inventory else 0) + quantity
            if existing_inventory:
                cursor.execute('UPDATE inventory SET current_stock=%s WHERE supply_id=%s', (new_stock, supply_id))
            else:
                cursor.execute('INSERT INTO inventory (supply_id, current_stock) VALUES (%s, %s)', (supply_id, new_stock))
            cursor.execute('INSERT INTO inventory_transactions (supply_id, transaction_type, quantity, balance_after, reference_type, reference_id) VALUES (%s, %s, %s, %s, %s, %s)', (supply_id, 'Stock In', quantity, new_stock, 'Receipt', receipt_id))
            write_audit_log(cursor, 'Receive Supplies', 'supply_receipts', receipt_id, 'Received supply ID ' + str(supply_id) + ', quantity: ' + str(quantity) + ', new stock: ' + str(new_stock) + '.')
            conn.commit()
    cursor.execute('SELECT supplies.* FROM supplies JOIN supplier_supplies ON supplies.supply_id=supplier_supplies.supply_id WHERE supplier_supplies.supplier_id=%s AND supplies.status="Active"', (receipt['supplier_id'],))
    supply_list = cursor.fetchall()
    cursor.execute('SELECT receipt_items.*, supplies.supply_name FROM receipt_items JOIN supplies ON receipt_items.supply_id=supplies.supply_id WHERE receipt_items.receipt_id=%s', (receipt_id,))
    items = cursor.fetchall()
    conn.close()
    return render_template('receipt_items.html', receipt=receipt, supplies=supply_list, items=items, error=error)

@app.route('/inventory/transactions') 
def inventory_transactions(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT inventory_transactions.*, supplies.supply_name FROM inventory_transactions JOIN supplies ON inventory_transactions.supply_id = supplies.supply_id ORDER BY inventory_transactions.created_at DESC') 
    all_transactions = cursor.fetchall() 
    conn.close() 
    return render_template('inventory_transactions.html', transactions=all_transactions)

@app.route('/departments') 
def departments(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT * FROM departments') 
    all_departments = cursor.fetchall() 
    conn.close() 
    return render_template('departments.html', departments=all_departments) 

@app.route('/departments/add', methods=['GET', 'POST']) 
def add_department(): 
    if request.method == 'POST': 
        name = request.form['department_name'] 
        conn = get_connection() 
        cursor = conn.cursor() 
        cursor.execute('INSERT INTO departments (department_name) VALUES (%s)', (name,)) 
        conn.commit() 
        conn.close() 
        return redirect('/departments') 
    return render_template('add_department.html')

@app.route('/employees') 
def employees(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    cursor.execute('SELECT employees.*, departments.department_name FROM employees LEFT JOIN departments ON employees.department_id = departments.department_id') 
    all_employees = cursor.fetchall() 
    conn.close() 
    return render_template('employees.html', employees=all_employees) 

@app.route('/employees/add', methods=['GET', 'POST']) 
def add_employee(): 
    conn = get_connection() 
    cursor = conn.cursor(dictionary=True) 
    error = None
    if request.method == 'POST': 
        first_name = request.form['first_name'] 
        last_name = request.form['last_name'] 
        position = request.form['position'] 
        department_id = request.form['department_id'] 
        email = request.form['email'] 
        contact_number = request.form['contact_number'] 
        if not is_valid_contact_number(contact_number.strip()):
            error = 'Contact Number must contain numbers only (no letters).'
        else:
            cursor.execute('INSERT INTO employees (first_name, last_name, position, department_id, email, contact_number) VALUES (%s, %s, %s, %s, %s, %s)', (first_name, last_name, position, department_id, email, contact_number)) 
            employee_id = cursor.lastrowid
            write_audit_log(cursor, 'Create Employee', 'employees', employee_id, 'Created employee: ' + first_name + ' ' + last_name)
            conn.commit() 
            conn.close() 
            return redirect('/employees') 
    cursor.execute('SELECT * FROM departments WHERE status="Active"') 
    department_list = cursor.fetchall() 
    conn.close()
    return render_template('add_employee.html', departments=department_list, error=error)


@app.route('/requests')
def requests_list():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    if session.get('role') == 'Requestor':
        employee_id = session.get('employee_id')
        if not employee_id:
            conn.close()
            return 'Your account is not linked to an employee record.', 403
        cursor.execute('SELECT supply_requests.*, employees.first_name, employees.last_name, departments.department_name, (SELECT COUNT(*) FROM request_items WHERE request_items.request_id = supply_requests.request_id) AS item_count FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id WHERE supply_requests.employee_id=%s ORDER BY supply_requests.request_id DESC', (employee_id,))
    else:
        cursor.execute('SELECT supply_requests.*, employees.first_name, employees.last_name, departments.department_name, (SELECT COUNT(*) FROM request_items WHERE request_items.request_id = supply_requests.request_id) AS item_count FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id ORDER BY supply_requests.request_id DESC')
    all_requests = cursor.fetchall()
    conn.close()
    return render_template('requests.html', requests=all_requests)




@app.route('/requests/add', methods=['GET', 'POST'])
def add_request():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        if session.get('role') == 'Requestor':
            employee_id = session.get('employee_id')
            if not employee_id:
                conn.close()
                return 'Your account is not linked to an employee record.', 403
        else:
            employee_id = request.form.get('employee_id', '').strip()
        request_number = request.form.get('request_number', '').strip()
        request_date = request.form.get('request_date', '').strip()
        purpose = request.form.get('purpose', '').strip()
        priority = request.form.get('priority', '').strip()
        required_date = request.form.get('required_date', '').strip() or None
        remarks = request.form.get('remarks', '').strip()
        if not request_number or not request_date or not priority or not employee_id:
            error = 'Please complete all required request fields.'
        elif not is_valid_date(request_date) or (required_date and not is_valid_date(required_date)):
            error = 'Please enter a valid request date and required date.'
        elif required_date and required_date < request_date:
            error = 'Required Date cannot be earlier than Request Date.'
        if error is None:
            cursor.execute('SELECT department_id FROM employees WHERE employee_id=%s AND status="Active"', (employee_id,))
            employee_row = cursor.fetchone()
            if not employee_row:
                error = 'Employee record not found or inactive. Please select a valid active employee.'
        if error is None:
            cursor.execute('SELECT request_id FROM supply_requests WHERE request_number=%s', (request_number,))
            if cursor.fetchone():
                error = 'That request number already exists.'
        if error is None:
            department_id = employee_row['department_id']
            cursor.execute('INSERT INTO supply_requests (request_number, employee_id, department_id, request_date, purpose, priority, required_date, remarks) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)', (request_number, employee_id, department_id, request_date, purpose, priority, required_date, remarks))
            new_request_id = cursor.lastrowid
            write_audit_log(cursor, 'Create Request', 'supply_requests', new_request_id, 'Created request: ' + request_number)
            conn.commit()
            conn.close()
            return redirect('/requests/items/' + str(new_request_id))
    cursor.execute('SELECT * FROM employees WHERE status="Active"')
    employee_list = cursor.fetchall()
    conn.close()
    return render_template('add_request.html', employees=employee_list, error=error)


@app.route('/receipts/add', methods=['GET', 'POST']) 
def add_receipt():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        receipt_number = request.form.get('receipt_number', '').strip()
        supplier_id = request.form.get('supplier_id', '').strip()
        delivery_date = request.form.get('delivery_date', '').strip()
        po_reference = request.form.get('po_reference', '').strip()
        received_by = request.form.get('received_by', '').strip()
        remarks = request.form.get('remarks', '').strip()
        if not receipt_number or not supplier_id or not delivery_date or not received_by:
            error = 'Receipt Number, Supplier, Delivery Date, and Received By are required.'
        elif not is_valid_date(delivery_date):
            error = 'Please enter a valid delivery date.'
        if error is None:
            cursor.execute('SELECT supplier_id FROM suppliers WHERE supplier_id=%s AND status="Active"', (supplier_id,))
            if not cursor.fetchone():
                error = 'Please select a valid active supplier.'
        if error is None:
            cursor.execute('SELECT receipt_id FROM supply_receipts WHERE receipt_number=%s', (receipt_number,))
            if cursor.fetchone():
                error = 'That receipt number already exists.'
        if error is None:
            cursor.execute('INSERT INTO supply_receipts (receipt_number, supplier_id, delivery_date, po_reference, received_by, remarks) VALUES (%s, %s, %s, %s, %s, %s)', (receipt_number, supplier_id, delivery_date, po_reference, received_by, remarks))
            new_receipt_id = cursor.lastrowid
            conn.commit()
            conn.close()
            return redirect('/receipts/items/' + str(new_receipt_id))
    cursor.execute('SELECT * FROM suppliers WHERE status="Active"')
    supplier_list = cursor.fetchall()
    conn.close()
    return render_template('add_receipt.html', suppliers=supplier_list, error=error)


@app.route('/requests/items/<int:request_id>', methods=['GET', 'POST'])
def request_items(request_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT * FROM supply_requests WHERE request_id=%s', (request_id,))
    req = cursor.fetchone()
    if not req:
        conn.close()
        return render_error_page(404, 'Request not found', 'The request record may have been deleted or the link may be incorrect.', 404)[0], 404
    if session.get('role') == 'Requestor':
        employee_id = session.get('employee_id')
        if not employee_id:
            conn.close()
            return 'Your account is not linked to an employee record.', 403
        if req['employee_id'] != employee_id:
            conn.close()
            return 'You are not authorized to access this request.', 403
    if request.args.get('msg') == 'no_items':
        error = 'A request cannot be submitted without items. Please add at least one item first.'
    editable = req['status'] in ('Draft', 'Returned')
    if request.method == 'POST' and not editable:
        error = 'This request has already been submitted and can no longer be modified.'
    elif request.method == 'POST':
        supply_id = request.form.get('supply_id', '').strip()
        quantity_text = request.form.get('requested_qty', '').strip()
        try:
            requested_qty = int(quantity_text)
        except (ValueError, TypeError):
            requested_qty = None
            error = 'Requested quantity must be a valid whole number.'
        if error is None and (not supply_id or not quantity_text):
            error = 'Please select a supply and enter a quantity.'
        elif error is None and requested_qty <= 0:
            error = 'Requested quantity must be greater than zero.'
        if error is None:
            cursor.execute('SELECT supply_id FROM supplies WHERE supply_id=%s AND status="Active"', (supply_id,))
            if not cursor.fetchone():
                error = 'Please select a valid active supply.'
        if error is None:
            cursor.execute('SELECT request_item_id FROM request_items WHERE request_id=%s AND supply_id=%s', (request_id, supply_id))
            if cursor.fetchone():
                error = 'This supply has already been added to this request.'
        if error is None:
            cursor.execute('SELECT current_stock FROM inventory WHERE supply_id=%s', (supply_id,))
            stock_row = cursor.fetchone()
            available = stock_row['current_stock'] if stock_row else 0
            if requested_qty > available:
                error = 'Requested quantity (' + str(requested_qty) + ') exceeds available stock (' + str(available) + ').'
        if error is None:
            cursor.execute('INSERT INTO request_items (request_id, supply_id, requested_qty) VALUES (%s, %s, %s)', (request_id, supply_id, requested_qty))
            conn.commit()
    cursor.execute('SELECT supplies.*, inventory.current_stock FROM supplies LEFT JOIN inventory ON supplies.supply_id=inventory.supply_id WHERE supplies.status="Active"')
    supply_list = cursor.fetchall()
    cursor.execute('SELECT request_items.*, supplies.supply_name, inventory.current_stock FROM request_items JOIN supplies ON request_items.supply_id=supplies.supply_id LEFT JOIN inventory ON supplies.supply_id=inventory.supply_id WHERE request_items.request_id=%s', (request_id,))
    items = cursor.fetchall()
    conn.close()
    return render_template('request_items.html', req=req, supplies=supply_list, items=items, error=error, editable=editable)



@app.route('/requests/submit/<int:request_id>')
def submit_request(request_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT * FROM supply_requests WHERE request_id=%s', (request_id,))
    req = cursor.fetchone()
    if not req:
        conn.close()
        return render_error_page(404, 'Request not found', 'The request record may have been deleted or the link may be incorrect.', 404)[0], 404
    if session.get('role') == 'Requestor':
        employee_id = session.get('employee_id')
        if not employee_id:
            conn.close()
            return 'Your account is not linked to an employee record.', 403
        if req['employee_id'] != employee_id:
            conn.close()
            return 'You are not authorized to submit this request.', 403
    cursor.execute('SELECT COUNT(*) AS item_count FROM request_items WHERE request_id=%s', (request_id,))
    count_row = cursor.fetchone()
    if req['status'] not in ('Draft', 'Returned'):
        conn.close()
        return redirect('/requests/items/' + str(request_id))
    if count_row['item_count'] == 0:
        conn.close()
        return redirect('/requests/items/' + str(request_id) + '?msg=no_items')
    cursor.execute('UPDATE supply_requests SET status="Submitted" WHERE request_id=%s', (request_id,))
    write_audit_log(cursor, 'Submit Request', 'supply_requests', request_id, 'Request ' + req['request_number'] + ' was submitted.')
    conn.commit()
    conn.close()
    return redirect('/requests')


@app.route('/approval-levels', methods=['GET', 'POST'])
def approval_levels():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        try:
            level_number = int(request.form['level_number'])
        except (ValueError, TypeError):
            level_number = None
            error = 'Level Number must be a whole number.'
        level_name = request.form['level_name']
        if error is None:
            cursor.execute('SELECT * FROM approval_levels WHERE level_number=%s', (level_number,))
            if cursor.fetchone():
                error = 'Level ' + str(level_number) + ' already exists.'
            else:
                cursor.execute('INSERT INTO approval_levels (level_number, level_name) VALUES (%s, %s)', (level_number, level_name))
                conn.commit()
    cursor.execute('SELECT * FROM approval_levels ORDER BY level_number')
    levels = cursor.fetchall()
    conn.close()
    return render_template('approval_levels.html', levels=levels, error=error)


@app.route('/approval-levels/edit/<int:level_id>', methods=['GET', 'POST'])
def edit_approval_level(level_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        try:
            level_number = int(request.form['level_number'])
        except (ValueError, TypeError):
            level_number = None
            error = 'Level Number must be a whole number.'
        level_name = request.form['level_name']
        if error is None:
            cursor.execute('SELECT * FROM approval_levels WHERE level_number=%s AND level_id<>%s', (level_number, level_id))
            if cursor.fetchone():
                error = 'Level ' + str(level_number) + ' already exists.'
            else:
                cursor.execute('UPDATE approval_levels SET level_number=%s, level_name=%s WHERE level_id=%s', (level_number, level_name, level_id))
                conn.commit()
                conn.close()
                return redirect('/approval-levels')
    cursor.execute('SELECT * FROM approval_levels WHERE level_id=%s', (level_id,))
    level = cursor.fetchone()
    conn.close()
    return render_template('edit_approval_level.html', level=level, error=error)


@app.route('/approval-levels/toggle/<int:level_id>')
def toggle_approval_level(level_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT status FROM approval_levels WHERE level_id=%s', (level_id,))
    current = cursor.fetchone()
    new_status = 'Inactive' if current['status'] == 'Active' else 'Active'
    cursor.execute('UPDATE approval_levels SET status=%s WHERE level_id=%s', (new_status, level_id))
    conn.commit()
    conn.close()
    return redirect('/approval-levels')


@app.route('/requests/review')
def approvals_list():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supply_requests.*, employees.first_name, employees.last_name, departments.department_name, (SELECT COUNT(*) FROM request_items WHERE request_items.request_id = supply_requests.request_id) AS item_count FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id WHERE supply_requests.status IN ("Submitted", "Under Review", "For Approval") ORDER BY supply_requests.request_id DESC')
    approval_requests = cursor.fetchall()
    conn.close()
    return render_template('approvals.html', requests=approval_requests)


@app.route('/requests/review/<int:request_id>', methods=['GET', 'POST'])
def review_request(request_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.args.get('msg') == 'remarks_required':
        error = 'Remarks are required when rejecting or returning a request.'
    elif request.args.get('msg') == 'invalid_decision':
        error = 'The selected approval decision is invalid. Please choose Approve, Reject, or Return.'
    elif request.args.get('msg') == 'invalid_approval':
        error = 'This request is not currently waiting for an approval decision, or no approval level is available.'
    cursor.execute('SELECT supply_requests.*, employees.first_name, employees.last_name, departments.department_name FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id=employees.employee_id LEFT JOIN departments ON supply_requests.department_id=departments.department_id WHERE supply_requests.request_id=%s', (request_id,))
    req = cursor.fetchone()
    if not req:
        conn.close()
        return render_error_page(404, 'Request not found', 'The request record may have been deleted or the link may be incorrect.', 404)[0], 404
    cursor.execute('SELECT request_items.*, supplies.supply_name, inventory.current_stock FROM request_items JOIN supplies ON request_items.supply_id=supplies.supply_id LEFT JOIN inventory ON request_items.supply_id=inventory.supply_id WHERE request_items.request_id=%s', (request_id,))
    items = cursor.fetchall()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'start' and req['status'] == 'Submitted':
            if not items:
                error = 'This request has no items and cannot be reviewed.'
            else:
                cursor.execute('UPDATE supply_requests SET status="Under Review" WHERE request_id=%s', (request_id,))
                conn.commit()
                conn.close()
                return redirect('/requests/review/' + str(request_id))
        elif action == 'save' and req['status'] == 'Under Review':
            for item in items:
                value_text = request.form.get('approved_' + str(item['request_item_id']), '').strip()
                try:
                    value = int(value_text)
                except (ValueError, TypeError):
                    error = 'Enter a valid whole-number approved quantity for ' + item['supply_name'] + '.'
                    break
                item['approved_qty'] = value
                available = item['current_stock'] or 0
                if value < 0 or value > item['requested_qty']:
                    error = 'Approved quantity for ' + item['supply_name'] + ' must be between 0 and the requested quantity (' + str(item['requested_qty']) + ').'
                    break
                if value > available:
                    error = 'Approved quantity for ' + item['supply_name'] + ' (' + str(value) + ') exceeds available stock (' + str(available) + ').'
                    break
            if not items:
                error = 'This request has no items to approve.'
            if error is None:
                for item in items:
                    cursor.execute('UPDATE request_items SET approved_qty=%s WHERE request_item_id=%s', (item['approved_qty'], item['request_item_id']))
                cursor.execute('UPDATE supply_requests SET review_remarks=%s, status="For Approval" WHERE request_id=%s', (request.form.get('review_remarks', '').strip(), request_id))
                conn.commit()
                conn.close()
                return redirect('/requests/review/' + str(request_id))
    next_level = None
    if req['status'] == 'For Approval':
        next_level = get_next_level(cursor, request_id)
    cursor.execute('SELECT approvals.*, approval_levels.level_name FROM approvals LEFT JOIN approval_levels ON approvals.approval_level=approval_levels.level_number WHERE approvals.request_id=%s ORDER BY approvals.approval_id', (request_id,))
    history = cursor.fetchall()
    conn.close()
    return render_template('review_request.html', req=req, items=items, error=error, next_level=next_level, history=history)

def get_next_level(cursor, request_id):
    cursor.execute('SELECT MAX(approval_id) AS last_id FROM approvals WHERE request_id=%s AND decision="Returned"', (request_id,))
    last_returned_id = cursor.fetchone()['last_id'] or 0
    cursor.execute('SELECT approval_level FROM approvals WHERE request_id=%s AND decision="Approved" AND approval_id>%s', (request_id, last_returned_id))
    approved_levels = [row['approval_level'] for row in cursor.fetchall()]
    cursor.execute('SELECT * FROM approval_levels WHERE status="Active" ORDER BY level_number')
    for level in cursor.fetchall():
        if level['level_number'] not in approved_levels:
            return level
    return None


@app.route('/requests/decide/<int:request_id>', methods=['POST'])
def decide_request(request_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT status FROM supply_requests WHERE request_id=%s', (request_id,))
    req = cursor.fetchone()
    if not req:
        conn.close()
        return render_error_page(404, 'Request not found', 'The request record may have been deleted or the link may be incorrect.', 404)[0], 404
    approver_name = session.get('username')
    decision = request.form.get('decision', '').strip()
    remarks = request.form.get('remarks', '').strip()
    level = get_next_level(cursor, request_id)
    if decision not in ('Approved', 'Rejected', 'Returned'):
        conn.close()
        return redirect('/requests/review/' + str(request_id) + '?msg=invalid_decision')
    if req['status'] != 'For Approval' or level is None:
        conn.close()
        return redirect('/requests/review/' + str(request_id) + '?msg=invalid_approval')
    if decision in ('Rejected', 'Returned') and remarks == '':
        conn.close()
        return redirect('/requests/review/' + str(request_id) + '?msg=remarks_required')
    cursor.execute('INSERT INTO approvals (request_id, approver_name, approval_level, decision, remarks) VALUES (%s, %s, %s, %s, %s)', (request_id, approver_name, level['level_number'], decision, remarks))
    if decision == 'Approved':
        if get_next_level(cursor, request_id) is None:
            cursor.execute('UPDATE supply_requests SET status="Approved" WHERE request_id=%s', (request_id,))
    else:
        cursor.execute('UPDATE supply_requests SET status=%s WHERE request_id=%s', (decision, request_id))
    write_audit_log(cursor, decision + ' Request', 'supply_requests', request_id, 'Request decision: ' + decision + '. Approval level: ' + str(level['level_number']) + '. Remarks: ' + remarks)
    conn.commit()
    conn.close()
    return redirect('/requests/review/' + str(request_id))

@app.route('/inventory')
def inventory_list():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supplies.supply_id, supplies.supply_code, supplies.supply_name, supplies.reorder_level, units.unit_name, COALESCE(inventory.current_stock, 0) AS stock, CASE WHEN COALESCE(inventory.current_stock, 0) = 0 THEN "Out of Stock" WHEN COALESCE(inventory.current_stock, 0) <= supplies.reorder_level THEN "Low Stock" ELSE "Available" END AS stock_status FROM supplies LEFT JOIN units ON supplies.unit_id = units.unit_id LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id ORDER BY supplies.supply_name')
    rows = cursor.fetchall()
    conn.close()
    return render_template('inventory.html', rows=rows)

@app.route('/inventory/adjustments', methods=['GET', 'POST'])
def stock_adjustments():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        supply_id = request.form.get('supply_id', '').strip()
        direction = request.form.get('direction', '').strip()
        quantity_text = request.form.get('quantity', '').strip()
        reason = request.form.get('reason', '').strip()
        adjusted_by = request.form.get('adjusted_by', '').strip()
        remarks = request.form.get('remarks', '').strip()
        try:
            quantity = int(quantity_text)
        except (ValueError, TypeError):
            quantity = None
            error = 'Quantity must be a valid whole number.'
        if error is None and (not supply_id or not adjusted_by or not reason or not quantity_text):
            error = 'Please complete all required adjustment fields.'
        elif error is None and quantity < 1:
            error = 'Quantity must be at least 1.'
        elif error is None and direction not in ('Increase', 'Decrease'):
            error = 'Please select a valid adjustment direction.'
        elif error is None and not remarks:
            error = 'Remarks are required for every adjustment.'
        if error is None:
            cursor.execute('SELECT supplies.supply_id FROM supplies WHERE supply_id=%s AND status="Active"', (supply_id,))
            if not cursor.fetchone():
                error = 'Please select a valid active supply.'
        if error is None:
            cursor.execute('SELECT current_stock FROM inventory WHERE supply_id=%s', (supply_id,))
            stock_row = cursor.fetchone()
            current_stock = stock_row['current_stock'] if stock_row else 0
            change = quantity if direction == 'Increase' else -quantity
            new_stock = current_stock + change
            if new_stock < 0:
                error = 'This adjustment would make stock negative. Current stock is ' + str(current_stock) + '.'
        if error is None:
            if stock_row:
                cursor.execute('UPDATE inventory SET current_stock=%s WHERE supply_id=%s', (new_stock, supply_id))
            else:
                cursor.execute('INSERT INTO inventory (supply_id, current_stock) VALUES (%s, %s)', (supply_id, new_stock))
            cursor.execute('INSERT INTO stock_adjustments (supply_id, quantity, reason, adjusted_by, remarks) VALUES (%s, %s, %s, %s, %s)', (supply_id, change, reason, adjusted_by, remarks))
            adjustment_id = cursor.lastrowid
            cursor.execute('INSERT INTO inventory_transactions (supply_id, transaction_type, quantity, balance_after, reference_type, reference_id) VALUES (%s, %s, %s, %s, %s, %s)', (supply_id, 'Adjustment', change, new_stock, 'Adjustment', adjustment_id))
            write_audit_log(cursor, 'Inventory Adjustment', 'stock_adjustments', adjustment_id, 'Supply ID: ' + str(supply_id) + ', change: ' + str(change) + ', new stock: ' + str(new_stock) + '. Reason: ' + reason + '. Remarks: ' + remarks)
            conn.commit()
            conn.close()
            return redirect('/inventory/adjustments')
    cursor.execute('SELECT supplies.supply_id, supplies.supply_code, supplies.supply_name, COALESCE(inventory.current_stock, 0) AS stock FROM supplies LEFT JOIN inventory ON supplies.supply_id=inventory.supply_id WHERE supplies.status="Active" ORDER BY supplies.supply_name')
    supply_list = cursor.fetchall()
    cursor.execute('SELECT stock_adjustments.*, supplies.supply_name FROM stock_adjustments JOIN supplies ON stock_adjustments.supply_id=supplies.supply_id ORDER BY stock_adjustments.adjustment_id DESC')
    adjustments = cursor.fetchall()
    conn.close()
    return render_template('stock_adjustments.html', supplies=supply_list, adjustments=adjustments, error=error)

@app.route('/inventory/physical-count', methods=['GET', 'POST'])
def physical_count():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        supply_id = request.form.get('supply_id', '').strip()
        actual_text = request.form.get('actual_qty', '').strip()
        counted_by = request.form.get('counted_by', '').strip()
        reason = request.form.get('reason', '').strip()
        try:
            actual_qty = int(actual_text)
        except (ValueError, TypeError):
            actual_qty = None
            error = 'Actual quantity must be a valid whole number.'
        if error is None and (not supply_id or not actual_text or not counted_by):
            error = 'Please select a supply, enter the actual quantity, and provide the counted-by name.'
        elif error is None and actual_qty < 0:
            error = 'Actual quantity cannot be negative.'
        if error is None:
            cursor.execute('SELECT current_stock FROM inventory WHERE supply_id=%s', (supply_id,))
            stock_row = cursor.fetchone()
            cursor.execute('SELECT supply_id FROM supplies WHERE supply_id=%s AND status="Active"', (supply_id,))
            if not cursor.fetchone():
                error = 'Please select a valid active supply.'
        if error is None:
            system_qty = stock_row['current_stock'] if stock_row else 0
            variance = actual_qty - system_qty
            if variance != 0 and reason == '':
                error = 'A reason is required when the actual count differs from the system quantity.'
        if error is None:
            cursor.execute('INSERT INTO physical_counts (supply_id, system_qty, actual_qty, variance, reason, counted_by) VALUES (%s, %s, %s, %s, %s, %s)', (supply_id, system_qty, actual_qty, variance, reason, counted_by))
            count_id = cursor.lastrowid
            if variance != 0:
                if stock_row:
                    cursor.execute('UPDATE inventory SET current_stock=%s WHERE supply_id=%s', (actual_qty, supply_id))
                else:
                    cursor.execute('INSERT INTO inventory (supply_id, current_stock) VALUES (%s, %s)', (supply_id, actual_qty))
                cursor.execute('INSERT INTO stock_adjustments (supply_id, quantity, reason, adjusted_by, remarks) VALUES (%s, %s, %s, %s, %s)', (supply_id, variance, 'Physical count difference', counted_by, reason))
                cursor.execute('INSERT INTO inventory_transactions (supply_id, transaction_type, quantity, balance_after, reference_type, reference_id) VALUES (%s, %s, %s, %s, %s, %s)', (supply_id, 'Adjustment', variance, actual_qty, 'Physical Count', count_id))
            write_audit_log(cursor, 'Physical Count', 'physical_counts', count_id, 'Supply ID: ' + str(supply_id) + ', system quantity: ' + str(system_qty) + ', actual quantity: ' + str(actual_qty) + ', variance: ' + str(variance) + '. Reason: ' + reason)
            conn.commit()
            conn.close()
            return redirect('/inventory/physical-count')
    cursor.execute('SELECT supplies.supply_id, supplies.supply_code, supplies.supply_name, COALESCE(inventory.current_stock, 0) AS stock FROM supplies LEFT JOIN inventory ON supplies.supply_id=inventory.supply_id WHERE supplies.status="Active" ORDER BY supplies.supply_name')
    supply_list = cursor.fetchall()
    cursor.execute('SELECT physical_counts.*, supplies.supply_name FROM physical_counts JOIN supplies ON physical_counts.supply_id=supplies.supply_id ORDER BY physical_counts.count_id DESC')
    counts = cursor.fetchall()
    conn.close()
    return render_template('physical_count.html', supplies=supply_list, counts=counts, error=error)

@app.route('/inventory/history/<int:supply_id>')
def inventory_history(supply_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supplies.*, units.unit_name FROM supplies LEFT JOIN units ON supplies.unit_id = units.unit_id WHERE supplies.supply_id=%s', (supply_id,))
    supply = cursor.fetchone()
    if not supply:
        conn.close()
        return render_error_page(404, 'Supply not found', 'The supply record may have been deleted or the link may be incorrect.', 404)[0], 404
    cursor.execute('SELECT current_stock FROM inventory WHERE supply_id=%s', (supply_id,))
    stock_row = cursor.fetchone()
    balance = stock_row['current_stock'] if stock_row else 0
    cursor.execute('SELECT COALESCE(SUM(CASE WHEN transaction_type="Stock In" THEN quantity ELSE 0 END), 0) AS total_in, COALESCE(SUM(CASE WHEN transaction_type="Issued" THEN ABS(quantity) ELSE 0 END), 0) AS total_out, COALESCE(SUM(CASE WHEN transaction_type="Adjustment" THEN quantity ELSE 0 END), 0) AS total_adjusted FROM inventory_transactions WHERE supply_id=%s', (supply_id,))
    totals = cursor.fetchone()
    cursor.execute('SELECT * FROM inventory_transactions WHERE supply_id=%s ORDER BY transaction_id DESC', (supply_id,))
    transactions = cursor.fetchall()
    conn.close()
    return render_template('inventory_history.html', supply=supply, balance=balance, totals=totals, transactions=transactions)

@app.route('/issuance')
def issuance_queue():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supply_requests.request_id, supply_requests.request_number, supply_requests.status, employees.first_name, employees.last_name, departments.department_name, (SELECT MAX(decided_at) FROM approvals WHERE approvals.request_id = supply_requests.request_id AND approvals.decision="Approved") AS date_approved, (SELECT COALESCE(SUM(issued_qty), 0) FROM request_items WHERE request_items.request_id = supply_requests.request_id) AS total_issued FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id WHERE supply_requests.status="Approved" ORDER BY date_approved')
    queue = cursor.fetchall()
    for row in queue:
        cursor.execute('SELECT supplies.supply_name, request_items.approved_qty, request_items.issued_qty, request_items.approved_qty - request_items.issued_qty AS remaining, units.unit_name FROM request_items JOIN supplies ON request_items.supply_id = supplies.supply_id LEFT JOIN units ON supplies.unit_id = units.unit_id WHERE request_items.request_id=%s AND request_items.approved_qty > request_items.issued_qty', (row['request_id'],))
        row['item_list'] = cursor.fetchall()
    conn.close()
    return render_template('issuance_queue.html', queue=queue)

@app.route('/issuance/issue/<int:request_id>', methods=['GET', 'POST'])
def issue_request(request_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT supply_requests.*, employees.first_name, employees.last_name, departments.department_name FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id=employees.employee_id LEFT JOIN departments ON supply_requests.department_id=departments.department_id WHERE supply_requests.request_id=%s', (request_id,))
    req = cursor.fetchone()
    if not req:
        conn.close()
        return render_error_page(404, 'Request not found', 'The request record may have been deleted or the link may be incorrect.', 404)[0], 404
    if req['status'] != 'Approved':
        conn.close()
        return render_error_page(400, 'Invalid issuance', 'Only fully approved requests can be issued. Return to the issuance queue and select an approved request.', 400)[0], 400
    cursor.execute('SELECT request_items.*, supplies.supply_name, supplies.unit_id, units.unit_name, COALESCE(inventory.current_stock, 0) AS stock FROM request_items JOIN supplies ON request_items.supply_id=supplies.supply_id LEFT JOIN units ON supplies.unit_id=units.unit_id LEFT JOIN inventory ON supplies.supply_id=inventory.supply_id WHERE request_items.request_id=%s AND request_items.approved_qty>request_items.issued_qty', (request_id,))
    items = cursor.fetchall()
    for item in items:
        item['remaining'] = item['approved_qty'] - item['issued_qty']
        item['max_issue'] = min(item['remaining'], item['stock'])
    if request.method == 'POST':
        issued_by = request.form.get('issued_by', '').strip()
        issuance_date = request.form.get('issuance_date', '').strip()
        remarks = request.form.get('remarks', '').strip()
        if not issued_by or not issuance_date:
            error = 'Issued By and Issuance Date are required.'
        elif not is_valid_date(issuance_date):
            error = 'Please enter a valid issuance date.'
        total = 0
        for item in items:
            qty_text = request.form.get('issue_' + str(item['request_item_id']), '').strip()
            try:
                qty = int(qty_text)
            except (ValueError, TypeError):
                error = 'Enter a valid whole-number quantity for ' + item['supply_name'] + '.'
                break
            item['issue_qty'] = qty
            if qty < 0 or qty > item['remaining']:
                error = 'Quantity for ' + item['supply_name'] + ' must be between 0 and the remaining approved quantity (' + str(item['remaining']) + ').'
                break
            if qty > item['stock']:
                error = 'Cannot issue ' + str(qty) + ' of ' + item['supply_name'] + '. Only ' + str(item['stock']) + ' in stock.'
                break
            total += qty
        if error is None and total == 0:
            error = 'Enter a quantity to issue for at least one item.'
        if error is None and not items:
            error = 'There are no approved items remaining to issue.'
        if error is None:
            cursor.execute('SELECT COALESCE(MAX(issuance_id), 0) + 1 AS next_id, YEAR(CURDATE()) AS year FROM issuances')
            number_row = cursor.fetchone()
            issuance_number = 'ISS-' + str(number_row['year']) + '-' + str(number_row['next_id']).zfill(5)
            cursor.execute('INSERT INTO issuances (issuance_number, request_id, issued_by, issuance_date, remarks) VALUES (%s, %s, %s, %s, %s)', (issuance_number, request_id, issued_by, issuance_date, remarks))
            issuance_id = cursor.lastrowid
            for item in items:
                qty = item['issue_qty']
                if qty > 0:
                    new_stock = item['stock'] - qty
                    cursor.execute('INSERT INTO issuance_items (issuance_id, supply_id, approved_qty, issued_qty, unit_id) VALUES (%s, %s, %s, %s, %s)', (issuance_id, item['supply_id'], item['approved_qty'], qty, item['unit_id']))
                    cursor.execute('UPDATE inventory SET current_stock=%s WHERE supply_id=%s', (new_stock, item['supply_id']))
                    cursor.execute('INSERT INTO inventory_transactions (supply_id, transaction_type, quantity, balance_after, reference_type, reference_id) VALUES (%s, %s, %s, %s, %s, %s)', (item['supply_id'], 'Issued', qty, new_stock, 'Issuance', issuance_id))
                    cursor.execute('UPDATE request_items SET issued_qty=issued_qty+%s WHERE request_item_id=%s', (qty, item['request_item_id']))
            cursor.execute('SELECT COUNT(*) AS pending FROM request_items WHERE request_id=%s AND approved_qty>issued_qty', (request_id,))
            if cursor.fetchone()['pending'] == 0:
                cursor.execute('UPDATE supply_requests SET status="Issued" WHERE request_id=%s', (request_id,))
            write_audit_log(cursor, 'Issue Supplies', 'issuances', issuance_id, 'Issued supplies for request ' + req['request_number'] + '. Issuance number: ' + issuance_number + '. Issued by: ' + issued_by + '.')
            conn.commit()
            conn.close()
            return redirect('/issuance/document/' + str(issuance_id))
    cursor.execute('SELECT CURDATE() AS today')
    today = cursor.fetchone()['today']
    conn.close()
    return render_template('issue_request.html', req=req, items=items, error=error, today=today)

@app.route('/issuances')
def issuance_records():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT issuances.*, supply_requests.request_number, employees.first_name, employees.last_name, departments.department_name FROM issuances JOIN supply_requests ON issuances.request_id = supply_requests.request_id LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id ORDER BY issuances.issuance_id DESC')
    records = cursor.fetchall()
    conn.close()
    return render_template('issuance_records.html', records=records)


@app.route('/issuance/document/<int:issuance_id>')
def issuance_document(issuance_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT issuances.*, supply_requests.request_number, employees.first_name, employees.last_name, departments.department_name FROM issuances JOIN supply_requests ON issuances.request_id = supply_requests.request_id LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id WHERE issuances.issuance_id=%s', (issuance_id,))
    issuance = cursor.fetchone()
    cursor.execute('SELECT issuance_items.*, supplies.supply_code, supplies.supply_name, units.unit_name FROM issuance_items JOIN supplies ON issuance_items.supply_id = supplies.supply_id LEFT JOIN units ON issuance_items.unit_id = units.unit_id WHERE issuance_items.issuance_id=%s', (issuance_id,))
    items = cursor.fetchall()
    conn.close()
    return render_template('issuance_document.html', issuance=issuance, items=items)

@app.route('/reports')
def reports_home():
    return render_template('reports.html')


@app.route('/reports/inventory')
def inventory_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supplies.supply_code, supplies.supply_name, supplies.reorder_level, supplies.unit_cost, supplies.status, supply_categories.category_name, units.unit_name, COALESCE(inventory.current_stock, 0) AS stock, COALESCE(inventory.current_stock, 0) * supplies.unit_cost AS stock_value FROM supplies LEFT JOIN supply_categories ON supplies.category_id = supply_categories.category_id LEFT JOIN units ON supplies.unit_id = units.unit_id LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id ORDER BY supply_categories.category_name, supplies.supply_name')
    all_supplies = cursor.fetchall()
    conn.close()
    low_stock = [row for row in all_supplies if row['status'] == 'Active' and row['stock'] > 0 and row['stock'] <= row['reorder_level']]
    out_of_stock = [row for row in all_supplies if row['status'] == 'Active' and row['stock'] == 0]
    categories = {}
    for row in all_supplies:
        name = row['category_name'] or 'Uncategorized'
        if name not in categories:
            categories[name] = {'category_name': name, 'supply_count': 0, 'total_stock': 0, 'total_value': 0}
        categories[name]['supply_count'] += 1
        categories[name]['total_stock'] += row['stock']
        categories[name]['total_value'] += row['stock_value']
    category_summary = sorted(categories.values(), key=lambda c: c['category_name'])
    total_units = sum(row['stock'] for row in all_supplies)
    total_value = sum(row['stock_value'] for row in all_supplies)
    return render_template('inventory_report.html', all_supplies=all_supplies, low_stock=low_stock, out_of_stock=out_of_stock, category_summary=category_summary, total_units=total_units, total_value=total_value)

@app.route('/reports/suppliers')
def supplier_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT suppliers.supplier_code, suppliers.supplier_name, suppliers.contact_person, suppliers.status, (SELECT GROUP_CONCAT(supplies.supply_name ORDER BY supplies.supply_name SEPARATOR ", ") FROM supplies JOIN supplier_supplies ON supplies.supply_id = supplier_supplies.supply_id WHERE supplier_supplies.supplier_id = suppliers.supplier_id) AS supply_names, (SELECT COUNT(*) FROM supply_receipts WHERE supply_receipts.supplier_id = suppliers.supplier_id) AS delivery_count, (SELECT COALESCE(SUM(receipt_items.quantity), 0) FROM receipt_items JOIN supply_receipts ON receipt_items.receipt_id = supply_receipts.receipt_id WHERE supply_receipts.supplier_id = suppliers.supplier_id) AS total_quantity, (SELECT COALESCE(SUM(receipt_items.total_cost), 0) FROM receipt_items JOIN supply_receipts ON receipt_items.receipt_id = supply_receipts.receipt_id WHERE supply_receipts.supplier_id = suppliers.supplier_id) AS total_cost FROM suppliers ORDER BY suppliers.supplier_name')
    supplier_list = cursor.fetchall()
    cursor.execute('SELECT supply_receipts.receipt_number, supply_receipts.delivery_date, suppliers.supplier_name, supplies.supply_name, receipt_items.quantity, receipt_items.unit_cost, receipt_items.total_cost FROM receipt_items JOIN supply_receipts ON receipt_items.receipt_id = supply_receipts.receipt_id JOIN suppliers ON supply_receipts.supplier_id = suppliers.supplier_id JOIN supplies ON receipt_items.supply_id = supplies.supply_id ORDER BY supply_receipts.delivery_date DESC, supply_receipts.receipt_id DESC')
    transactions = cursor.fetchall()
    conn.close()
    grand_quantity = sum(row['quantity'] for row in transactions)
    grand_cost = sum(row['total_cost'] for row in transactions)
    return render_template('supplier_report.html', supplier_list=supplier_list, transactions=transactions, grand_quantity=grand_quantity, grand_cost=grand_cost)

def status_group(status):
    # Groups the detailed statuses into the four report categories
    if status in ('Submitted', 'Under Review', 'For Approval'):
        return 'pending'
    if status in ('Approved', 'Issued'):
        return 'approved'
    if status == 'Rejected':
        return 'rejected'
    return 'other'


def add_to_summary(summary, name, group):
    # Adds one request to the count for a department or employee
    if name not in summary:
        summary[name] = {'name': name, 'total': 0, 'pending': 0, 'approved': 0, 'rejected': 0, 'other': 0}
    summary[name]['total'] += 1
    summary[name][group] += 1


@app.route('/reports/requests')
def request_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    department_filter = request.args.get('department_id', '')
    employee_filter = request.args.get('employee_id', '')
    status_filter = request.args.get('status_group', '')
    query = 'SELECT supply_requests.request_number, supply_requests.request_date, supply_requests.priority, supply_requests.status, employees.first_name, employees.last_name, departments.department_name, (SELECT COUNT(*) FROM request_items WHERE request_items.request_id = supply_requests.request_id) AS item_count FROM supply_requests LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id'
    conditions = []
    params = []
    if date_from:
        conditions.append('supply_requests.request_date >= %s')
        params.append(date_from)
    if date_to:
        conditions.append('supply_requests.request_date <= %s')
        params.append(date_to)
    if department_filter:
        conditions.append('supply_requests.department_id = %s')
        params.append(department_filter)
    if employee_filter:
        conditions.append('supply_requests.employee_id = %s')
        params.append(employee_filter)
    if status_filter == 'pending':
        conditions.append('supply_requests.status IN ("Submitted", "Under Review", "For Approval")')
    elif status_filter == 'approved':
        conditions.append('supply_requests.status IN ("Approved", "Issued")')
    elif status_filter == 'rejected':
        conditions.append('supply_requests.status = "Rejected"')
    elif status_filter == 'returned':
        conditions.append('supply_requests.status = "Returned"')
    elif status_filter == 'draft':
        conditions.append('supply_requests.status = "Draft"')
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY supply_requests.request_date DESC, supply_requests.request_id DESC'
    cursor.execute(query, tuple(params))
    rows = cursor.fetchall()
    cursor.execute('SELECT * FROM departments ORDER BY department_name')
    department_list = cursor.fetchall()
    cursor.execute('SELECT * FROM employees ORDER BY first_name, last_name')
    employee_list = cursor.fetchall()
    conn.close()
    totals = {'total': len(rows), 'pending': 0, 'approved': 0, 'rejected': 0, 'other': 0}
    by_department = {}
    by_employee = {}
    for row in rows:
        group = status_group(row['status'])
        totals[group] += 1
        add_to_summary(by_department, row['department_name'] or 'No department', group)
        add_to_summary(by_employee, ((row['first_name'] or '') + ' ' + (row['last_name'] or '')).strip(), group)
    department_summary = sorted(by_department.values(), key=lambda d: d['name'])
    employee_summary = sorted(by_employee.values(), key=lambda d: d['name'])
    return render_template('request_report.html', rows=rows, totals=totals, department_summary=department_summary, employee_summary=employee_summary, department_list=department_list, employee_list=employee_list, date_from=date_from, date_to=date_to, selected_department=department_filter, selected_employee=employee_filter, selected_status=status_filter)

def add_issuance_to_summary(summary, name, row):
    # Counts distinct issuances and adds up the quantity for a department or employee
    if name not in summary:
        summary[name] = {'name': name, 'ids': set(), 'quantity': 0}
    summary[name]['ids'].add(row['issuance_id'])
    summary[name]['quantity'] += row['issued_qty']


@app.route('/reports/issuance')
def issuance_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    department_filter = request.args.get('department_id', '')
    employee_filter = request.args.get('employee_id', '')
    query = 'SELECT issuances.issuance_id, issuances.issuance_number, issuances.issuance_date, supply_requests.request_number, employees.first_name, employees.last_name, departments.department_name, supplies.supply_name, units.unit_name, issuance_items.issued_qty FROM issuance_items JOIN issuances ON issuance_items.issuance_id = issuances.issuance_id JOIN supply_requests ON issuances.request_id = supply_requests.request_id LEFT JOIN employees ON supply_requests.employee_id = employees.employee_id LEFT JOIN departments ON supply_requests.department_id = departments.department_id JOIN supplies ON issuance_items.supply_id = supplies.supply_id LEFT JOIN units ON supplies.unit_id = units.unit_id'
    conditions = []
    params = []
    if date_from:
        conditions.append('issuances.issuance_date >= %s')
        params.append(date_from)
    if date_to:
        conditions.append('issuances.issuance_date <= %s')
        params.append(date_to)
    if department_filter:
        conditions.append('supply_requests.department_id = %s')
        params.append(department_filter)
    if employee_filter:
        conditions.append('supply_requests.employee_id = %s')
        params.append(employee_filter)
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY issuances.issuance_date DESC, issuances.issuance_id DESC'
    cursor.execute(query, tuple(params))
    rows = cursor.fetchall()
    cursor.execute('SELECT * FROM departments ORDER BY department_name')
    department_list = cursor.fetchall()
    cursor.execute('SELECT * FROM employees ORDER BY first_name, last_name')
    employee_list = cursor.fetchall()
    conn.close()
    issuance_ids = set()
    total_quantity = 0
    by_supply = {}
    by_department = {}
    by_employee = {}
    for row in rows:
        issuance_ids.add(row['issuance_id'])
        total_quantity += row['issued_qty']
        if row['supply_name'] not in by_supply:
            by_supply[row['supply_name']] = {'name': row['supply_name'], 'unit': row['unit_name'], 'times': 0, 'quantity': 0}
        by_supply[row['supply_name']]['times'] += 1
        by_supply[row['supply_name']]['quantity'] += row['issued_qty']
        add_issuance_to_summary(by_department, row['department_name'] or 'No department', row)
        add_issuance_to_summary(by_employee, ((row['first_name'] or '') + ' ' + (row['last_name'] or '')).strip(), row)
    top_supplies = sorted(by_supply.values(), key=lambda s: (s['times'], s['quantity']), reverse=True)[:10]
    department_summary = sorted(by_department.values(), key=lambda d: d['quantity'], reverse=True)
    employee_summary = sorted(by_employee.values(), key=lambda d: d['quantity'], reverse=True)
    return render_template('issuance_report.html', rows=rows, issuance_count=len(issuance_ids), total_quantity=total_quantity, supply_count=len(by_supply), top_supplies=top_supplies, department_summary=department_summary, employee_summary=employee_summary, department_list=department_list, employee_list=employee_list, date_from=date_from, date_to=date_to, selected_department=department_filter, selected_employee=employee_filter)

@app.route('/reports/movement')
def movement_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    supply_filter = request.args.get('supply_id', '')
    type_filter = request.args.get('transaction_type', '')
    query = 'SELECT inventory_transactions.*, supplies.supply_code, supplies.supply_name FROM inventory_transactions JOIN supplies ON inventory_transactions.supply_id = supplies.supply_id'
    conditions = []
    params = []
    if date_from:
        conditions.append('DATE(inventory_transactions.created_at) >= %s')
        params.append(date_from)
    if date_to:
        conditions.append('DATE(inventory_transactions.created_at) <= %s')
        params.append(date_to)
    if supply_filter:
        conditions.append('inventory_transactions.supply_id = %s')
        params.append(supply_filter)
    if type_filter in ('Stock In', 'Issued', 'Adjustment'):
        conditions.append('inventory_transactions.transaction_type = %s')
        params.append(type_filter)
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY inventory_transactions.transaction_id DESC'
    cursor.execute(query, tuple(params))
    rows = cursor.fetchall()
    cursor.execute('SELECT supplies.supply_id, supplies.supply_code, supplies.supply_name, COALESCE(inventory.current_stock, 0) AS balance FROM supplies LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id ORDER BY supplies.supply_name')
    all_supplies = cursor.fetchall()
    conn.close()
    movement = {}
    for s in all_supplies:
        if not supply_filter or str(s['supply_id']) == supply_filter:
            movement[s['supply_id']] = {'code': s['supply_code'], 'name': s['supply_name'], 'stock_in': 0, 'stock_out': 0, 'adjusted': 0, 'balance': s['balance']}
    totals = {'stock_in': 0, 'stock_out': 0, 'adjusted': 0}
    daily = {}
    for row in rows:
        qty = row['quantity']
        if row['transaction_type'] == 'Stock In':
            field = 'stock_in'
        elif row['transaction_type'] == 'Issued':
            field = 'stock_out'
            qty = abs(qty)
        else:
            field = 'adjusted'
        day = str(row['created_at'])[:10]
        if day not in daily:
            daily[day] = {'day': day, 'stock_in': 0, 'stock_out': 0, 'adjusted': 0}
        daily[day][field] += qty
        totals[field] += qty
        if row['supply_id'] in movement:
            movement[row['supply_id']][field] += qty
    movement_list = list(movement.values())
    daily_list = sorted(daily.values(), key=lambda d: d['day'], reverse=True)
    return render_template('movement_report.html', rows=rows, totals=totals, movement_list=movement_list, daily_list=daily_list, supply_options=all_supplies, date_from=date_from, date_to=date_to, selected_supply=supply_filter, selected_type=type_filter)

@app.route('/reports/reorder')
def reorder_report():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT supplies.supply_code, supplies.supply_name, supplies.reorder_level, supplies.maximum_stock, units.unit_name, COALESCE(inventory.current_stock, 0) AS stock, (SELECT GROUP_CONCAT(suppliers.supplier_name ORDER BY suppliers.supplier_name SEPARATOR ", ") FROM suppliers JOIN supplier_supplies ON suppliers.supplier_id = supplier_supplies.supplier_id WHERE supplier_supplies.supply_id = supplies.supply_id AND suppliers.status = "Active") AS supplier_names FROM supplies LEFT JOIN units ON supplies.unit_id = units.unit_id LEFT JOIN inventory ON supplies.supply_id = inventory.supply_id WHERE supplies.status = "Active" AND COALESCE(inventory.current_stock, 0) <= supplies.reorder_level ORDER BY COALESCE(inventory.current_stock, 0), supplies.supply_name')
    rows = cursor.fetchall()
    conn.close()
    for row in rows:
        row['action'] = 'Urgent' if row['stock'] == 0 else 'Reorder'
        row['suggested'] = row['maximum_stock'] - row['stock'] if row['maximum_stock'] > row['stock'] else None
    urgent_count = len([row for row in rows if row['action'] == 'Urgent'])
    return render_template('reorder_report.html', rows=rows, urgent_count=urgent_count, reorder_count=len(rows) - urgent_count)

ROLE_AREAS = {
    'Administrator': ['dashboard', 'masters', 'receiving', 'inventory', 'requests', 'approvals', 'issuance', 'reports', 'admin'],
    'Supply Officer': ['dashboard', 'masters', 'receiving', 'inventory', 'requests', 'issuance', 'reports'],
    'Department Head': ['dashboard', 'requests', 'approvals'],
    'Inventory Clerk': ['dashboard', 'receiving', 'inventory'],
    'Requestor': ['requests'],
    'Management': ['dashboard', 'reports'],
}


def get_area(path):
    # Works out which part of the system a web address belongs to
    if path == '/':
        return 'dashboard'
    if path.startswith('/requests/review') or path.startswith('/requests/decide'):
        return 'approvals'
    if path.startswith('/requests'):
        return 'requests'
    if path.startswith('/approval-levels') or path.startswith('/users') or path.startswith('/audit-logs'):
        return 'admin'
    if path.startswith('/receipts'):
        return 'receiving'
    if path.startswith('/inventory'):
        return 'inventory'
    if path.startswith('/issuance'):
        return 'issuance'
    if path.startswith('/reports'):
        return 'reports'
    if path.startswith('/account') or path == '/logout':
        return 'account'
    for prefix in ('/categories', '/units', '/supplies', '/suppliers', '/departments', '/employees'):
        if path.startswith(prefix):
            return 'masters'
    return None


@app.context_processor
def inject_permissions():
    # Lets templates ask can('reports') to show or hide menu links
    def can(area):
        return area in ROLE_AREAS.get(session.get('role'), [])
    return {'can': can}


@app.before_request
def require_login():
    if request.endpoint in ('login', 'static'):
        return None
    if 'user_id' not in session:
        return redirect('/login')
    area = get_area(request.path)
    if area is None or area == 'account':
        return None
    if area not in ROLE_AREAS.get(session['role'], []):
        return render_template('forbidden.html'), 403

@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute('SELECT users.*, roles.role_name, (users.locked_until IS NOT NULL AND users.locked_until > NOW()) AS is_locked FROM users JOIN roles ON users.role_id = roles.role_id WHERE users.username=%s', (username,))
        user = cursor.fetchone()
        if user and user['is_locked']:
            error = 'Too many failed attempts. This account is locked for 15 minutes.'
        elif user and user['status'] == 'Active' and check_password_hash(user['password_hash'], password):
            cursor.execute('UPDATE users SET failed_attempts=0, locked_until=NULL WHERE user_id=%s', (user['user_id'],))
            write_audit_log(cursor, 'Login', 'users', user['user_id'], 'User logged in successfully.', user['user_id'])
            conn.commit()
            conn.close()
            session.clear()
            session['user_id'] = user['user_id']
            session['username'] = user['username']
            session['role'] = user['role_name']
            session['user_id'] = user['user_id']
            session['employee_id'] = user['employee_id']
            return redirect('/' if 'dashboard' in ROLE_AREAS.get(user['role_name'], []) else '/requests')
        else:
            error = 'Invalid username or password.'
            if user:
                attempts = (user['failed_attempts'] or 0) + 1
                if attempts >= 5:
                    cursor.execute('UPDATE users SET failed_attempts=0, locked_until=DATE_ADD(NOW(), INTERVAL 15 MINUTE) WHERE user_id=%s', (user['user_id'],))
                else:
                    cursor.execute('UPDATE users SET failed_attempts=%s WHERE user_id=%s', (attempts, user['user_id']))
                conn.commit()
        conn.close()
    return render_template('login.html', error=error)


@app.route('/logout')
def logout():
    conn = get_connection()
    cursor = conn.cursor()
    write_audit_log(cursor, 'Logout', 'users', session.get('user_id'), 'User logged out.')
    conn.commit()
    conn.close()
    session.clear()
    return redirect('/login')


@app.route('/account/password', methods=['GET', 'POST'])
def change_password():
    error = None
    message = None
    if request.method == 'POST':
        current_password = request.form['current_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute('SELECT password_hash FROM users WHERE user_id=%s', (session['user_id'],))
        user = cursor.fetchone()
        if not check_password_hash(user['password_hash'], current_password):
            error = 'Your current password is incorrect.'
        elif len(new_password) < 8:
            error = 'The new password must be at least 8 characters long.'
        elif new_password != confirm_password:
            error = 'The new passwords do not match.'
        else:
            cursor.execute('UPDATE users SET password_hash=%s WHERE user_id=%s', (generate_password_hash(new_password), session['user_id']))
            conn.commit()
            message = 'Your password has been changed.'
        conn.close()
    return render_template('change_password.html', error=error, message=message)

@app.route('/users')
def users_list():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT users.user_id, users.username, users.status, (users.locked_until IS NOT NULL AND users.locked_until > NOW()) AS is_locked, roles.role_name, employees.first_name, employees.last_name FROM users JOIN roles ON users.role_id = roles.role_id LEFT JOIN employees ON users.employee_id = employees.employee_id ORDER BY users.username')
    all_users = cursor.fetchall()
    conn.close()
    return render_template('users.html', users=all_users)


@app.route('/users/add', methods=['GET', 'POST'])
def add_user():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        role_id = request.form['role_id']
        employee_id = request.form['employee_id'] or None
        cursor.execute('SELECT user_id FROM users WHERE username=%s', (username,))
        taken = cursor.fetchone()
        cursor.execute('SELECT role_name FROM roles WHERE role_id=%s', (role_id,))
        role_row = cursor.fetchone()
        employee_valid = True
        if employee_id:
            cursor.execute('SELECT employee_id FROM employees WHERE employee_id=%s AND status="Active"', (employee_id,))
            employee_valid = cursor.fetchone() is not None
        if not username:
            error = 'Username is required.'
        elif not role_row:
            error = 'Please select a valid role.'
        elif taken:
            error = 'That username is already taken.'
        elif len(password) < 8:
            error = 'The password must be at least 8 characters long.'
        elif role_row['role_name'] == 'Requestor' and not employee_id:
            error = 'A Requestor must be linked to an employee.'
        elif employee_id and not employee_valid:
            error = 'Please select a valid active employee.'
        else:
            cursor.execute('INSERT INTO users (username, password_hash, role_id, employee_id) VALUES (%s, %s, %s, %s)', (username, generate_password_hash(password), role_id, employee_id))
            new_user_id = cursor.lastrowid
            write_audit_log(cursor, 'Create User', 'users', new_user_id, 'Created user account: ' + username)
            conn.commit()
            conn.close()
            return redirect('/users')
    cursor.execute('SELECT * FROM roles ORDER BY role_name')
    role_list = cursor.fetchall()
    cursor.execute('SELECT * FROM employees WHERE status="Active" ORDER BY first_name, last_name')
    employee_list = cursor.fetchall()
    conn.close()
    return render_template('user_form.html', user=None, roles=role_list, employees=employee_list, error=error)


@app.route('/users/edit/<int:user_id>', methods=['GET', 'POST'])
def edit_user(user_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT * FROM users WHERE user_id=%s', (user_id,))
    user = cursor.fetchone()
    if request.method == 'POST':
        role_id = request.form['role_id']
        employee_id = request.form['employee_id'] or None
        if user_id == session['user_id']:
            role_id = user['role_id']
        cursor.execute('SELECT role_name FROM roles WHERE role_id=%s', (role_id,))
        role_row = cursor.fetchone()
        employee_valid = True
        if employee_id:
            cursor.execute('SELECT employee_id FROM employees WHERE employee_id=%s AND status="Active"', (employee_id,))
            employee_valid = cursor.fetchone() is not None
        if not role_row:
            error = 'Please select a valid role.'
        elif role_row['role_name'] == 'Requestor' and not employee_id:
            error = 'A Requestor must be linked to an employee.'
        elif employee_id and not employee_valid:
            error = 'Please select a valid active employee.'
        else:
            cursor.execute('UPDATE users SET role_id=%s, employee_id=%s WHERE user_id=%s', (role_id, employee_id, user_id))
            write_audit_log(cursor, 'Update User', 'users', user_id, 'Updated user account: ' + user['username'])
            conn.commit()
            conn.close()
            return redirect('/users')
    cursor.execute('SELECT * FROM roles ORDER BY role_name')
    role_list = cursor.fetchall()
    cursor.execute('SELECT * FROM employees WHERE status="Active" ORDER BY first_name, last_name')
    employee_list = cursor.fetchall()
    conn.close()
    return render_template('user_form.html', user=user, roles=role_list, employees=employee_list, error=error)


@app.route('/users/reset/<int:user_id>', methods=['GET', 'POST'])
def reset_user_password(user_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    cursor.execute('SELECT username FROM users WHERE user_id=%s', (user_id,))
    user = cursor.fetchone()
    if request.method == 'POST':
        new_password = request.form['new_password']
        if len(new_password) < 8:
            error = 'The password must be at least 8 characters long.'
        else:
            cursor.execute('UPDATE users SET password_hash=%s, failed_attempts=0, locked_until=NULL WHERE user_id=%s', (generate_password_hash(new_password), user_id))
            write_audit_log(cursor, 'Reset User Password', 'users', user_id, 'Reset password for user: ' + user['username'])
            conn.commit()
            conn.close()
            return redirect('/users')
    conn.close()
    return render_template('reset_user_password.html', user=user, error=error)


@app.route('/users/toggle/<int:user_id>')
def toggle_user(user_id):
    if user_id != session['user_id']:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute('SELECT status FROM users WHERE user_id=%s', (user_id,))
        current = cursor.fetchone()
        new_status = 'Inactive' if current['status'] == 'Active' else 'Active'
        cursor.execute('UPDATE users SET status=%s WHERE user_id=%s', (new_status, user_id))
        write_audit_log(cursor, 'Change User Status', 'users', user_id, 'Changed status for ' + str(user_id) + ' to ' + new_status)
        conn.commit()
        conn.close()
    return redirect('/users')


@app.route('/audit-logs')
def audit_logs():
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute('SELECT audit_logs.*, users.username FROM audit_logs LEFT JOIN users ON audit_logs.user_id = users.user_id ORDER BY audit_logs.created_at DESC, audit_logs.log_id DESC')
    logs = cursor.fetchall()
    conn.close()
    return render_template('audit_logs.html', logs=logs)

if __name__ == '__main__':  
    app.run(host="0.0.0.0", port=5500)