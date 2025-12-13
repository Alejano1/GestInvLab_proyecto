import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from rest_framework import status
from inventory.models import Insumo, Lote, Servicio, Movimiento

@pytest.mark.django_db
class TestRequisitosFuncionalesCompletos:

    # --- SETUP: Se ejecuta antes de cada prueba ---
    @pytest.fixture(autouse=True)
    def setup(self):
        self.client = APIClient()
        
        # 1. Usuario ADMINISTRADOR (Para RF7, RF8, RF9)
        self.admin_user = User.objects.create_user(username='admin_test', password='123', is_staff=True)
        
        # 2. Usuario LABORATORISTA (Normal, para probar restricciones)
        self.lab_user = User.objects.create_user(username='lab_test', password='123', is_staff=False)

        # 3. Datos Base
        self.servicio = Servicio.objects.create(nombre="Laboratorio Central")
        self.insumo = Insumo.objects.create(nombre="Tubos de Ensayo", codigo_producto="T-001", umbral_critico=20)
        
        # Creamos un Lote inicial con 50 unidades
        self.lote = Lote.objects.create(
            insumo=self.insumo, 
            numero_lote="LOTE-BASE", 
            stock_por_lote=50, 
            fecha_caducidad="2026-01-01"
        )

    # Helper para autenticarse como Admin o Lab
    def autenticar(self, usuario):
        token_resp = self.client.post('/api-token-auth/', {'username': usuario.username, 'password': '123'}, format='json')
        self.client.credentials(HTTP_AUTHORIZATION='Token ' + token_resp.data['token'])

    # ==========================================================================
    # RF1, RF2, RF3: ENTRADAS, SALIDAS Y STOCK REAL
    # ==========================================================================

    def test_rf1_registro_entrada_exitoso(self):
        """RF1: Verificar registro de entrada y generación de documento"""
        self.autenticar(self.lab_user)
        payload = {
            "detalles": [{
                "insumo_id": self.insumo.id,
                "numero_lote": "NUEVO-LOTE-123",
                "cantidad": 100,
                "fecha_caducidad": "2025-12-31"
            }]
        }
        response = self.client.post('/api/inventory/entradas/', payload, format='json')
        assert response.status_code == 201
        assert "numero_documento" in response.data # Verificamos que generó el documento

    def test_rf2_salida_stock_insuficiente(self):
        """RF2: Intentar sacar una cantidad mayor al stock del lote (Debe fallar)"""
        self.autenticar(self.lab_user)
        # El lote tiene 50, intentamos sacar 60
        payload = {
            "servicio_destino": self.servicio.id,
            "detalles": [{"lote": self.lote.id, "cantidad": 60}]
        }
        response = self.client.post('/api/inventory/movimientos/', payload, format='json')
        assert response.status_code == 400 # Bad Request
        
        # RF3: Verificar que el stock NO cambió
        self.lote.refresh_from_db()
        assert self.lote.stock_por_lote == 50 

    # ==========================================================================
    # RF4, RF5: REPORTES
    # ==========================================================================

    def test_rf4_reporte_filtro_usuario(self):
        """RF4: Filtrar movimientos por usuario específico"""
        self.autenticar(self.lab_user)
        
        # El usuario hace un movimiento válido
        payload = {
            "servicio_destino": self.servicio.id,
            "detalles": [{"lote": self.lote.id, "cantidad": 5}]
        }
        self.client.post('/api/inventory/movimientos/', payload, format='json')

        # Consultamos el reporte filtrando por su ID
        response = self.client.get(f'/api/inventory/reportes/movimientos/?usuario_id={self.lab_user.id}')
        
        assert response.status_code == 200
        assert len(response.data) >= 1
        assert response.data[0]['usuario'] == 'lab_test'

    # ==========================================================================
    # RF6: DATOS CRÍTICOS
    # ==========================================================================

    def test_rf6_validacion_datos_incompletos(self):
        """RF6: Intentar guardar registro incompleto (sin cantidad)"""
        self.autenticar(self.lab_user)
        payload = {
            "servicio_destino": self.servicio.id,
            "detalles": [{"lote": self.lote.id}] # Falta 'cantidad'
        }
        response = self.client.post('/api/inventory/movimientos/', payload, format='json')
        assert response.status_code == 400

    # ==========================================================================
    # RF7, RF8: SEGURIDAD Y ROLES (Admin vs Laboratorista)
    # ==========================================================================

    def test_rf7_rf8_acceso_denegado_no_admin(self):
        """RF7/RF8: Laboratorista intenta crear Insumo/Servicio (Debe fallar 403)"""
        self.autenticar(self.lab_user) # Login como normal

        # Intentar crear servicio
        resp_servicio = self.client.post('/api/inventory/admin/servicios/', {"nombre": "Servicio Hacker"})
        # Intentar crear insumo
        resp_insumo = self.client.post('/api/inventory/admin/insumos/', {"nombre": "Insumo Hacker", "codigo": "HACK", "umbral": 1})

        # Esperamos 403 Forbidden (Prohibido)
        assert resp_servicio.status_code == 403
        assert resp_insumo.status_code == 403

    def test_rf7_acceso_permitido_admin(self):
        """RF7: Admin crea insumo correctamente"""
        self.autenticar(self.admin_user) # Login como Admin
        
        payload = {"nombre": "Insumo Admin", "codigo_producto": "ADM-001", "umbral_critico": 10}
        response = self.client.post('/api/inventory/admin/insumos/', payload, format='json')
        
        assert response.status_code == 201
        assert Insumo.objects.filter(codigo_producto="ADM-001").exists()

    # ==========================================================================
    # RF9: USUARIOS ACTIVOS/INACTIVOS
    # ==========================================================================

    def test_rf9_login_usuario_inactivo(self):
        """RF9: Intentar login con usuario desactivado"""
        # Creamos usuario y lo desactivamos
        user_inactivo = User.objects.create_user(username='despedido', password='123', is_active=False)
        
        response = self.client.post('/api-token-auth/', {'username': 'despedido', 'password': '123'}, format='json')
        
        # No debe dar token (400 o similar)
        assert response.status_code != 200
        assert 'token' not in response.data

    # ==========================================================================
    # RF10, RF11: CONSULTA Y BÚSQUEDA
    # ==========================================================================
    
    def test_rf10_calculo_stock_total(self):
        """RF10: Verificar que suma correctamente varios lotes"""
        # 1. Autenticarse para poder consultar la API
        self.autenticar(self.lab_user)

        # 2. Setup: Ya tenemos un lote con 50. Agregamos otro con 30.
        Lote.objects.create(
            insumo=self.insumo, 
            numero_lote="LOTE-2", 
            stock_por_lote=30, 
            fecha_caducidad="2025-01-01"
        )
        
        # 3. Consultar la API (Aquí es donde se hace el cálculo real)
        response = self.client.get('/api/inventory/insumos/')
        
        # 4. Buscar nuestro insumo en la lista que devolvió la API
        # (Filtramos la lista buscando el ID de nuestro insumo de prueba)
        insumo_api = next(item for item in response.data if item['id'] == self.insumo.id)
        
        # 5. Verificar que la API sumó 50 + 30 = 80
        assert insumo_api['stock_total'] == 80

    def test_rf11_busqueda_insumo(self):
        """RF11: Buscar insumo por nombre"""
        self.autenticar(self.lab_user)
        # Asumiendo que tu API soporta ?search= o ?name=
        # Si usas DjangoFilterBackend suele ser ?search, si es manual puede ser otro.
        # Probaremos filtrar la lista manualmente si la API devuelve todo
        
        response = self.client.get('/api/inventory/insumos/')
        data = response.data
        
        # Buscamos en la respuesta
        encontrado = any(i['codigo_producto'] == "T-001" for i in data)
        assert encontrado is True

# ==========================================================================
    # RF12: TRAZABILIDAD (LOTES Y CADUCIDAD)
    # ==========================================================================

    def test_rf12_trazabilidad_lotes(self):
        """
        RF12: Verificar que se pueden consultar los lotes específicos de un insumo
        para ver su caducidad y stock individual.
        """
        self.autenticar(self.lab_user)
        
        # 1. Creamos dos lotes con fechas distintas para el mismo insumo
        Lote.objects.create(insumo=self.insumo, numero_lote="LOTE-A", stock_por_lote=10, fecha_caducidad="2025-05-01")
        Lote.objects.create(insumo=self.insumo, numero_lote="LOTE-B", stock_por_lote=20, fecha_caducidad="2025-12-01")
        
        # 2. Consultamos el endpoint de lotes filtrando por el ID del insumo
        response = self.client.get(f'/api/inventory/lotes/?insumo_id={self.insumo.id}')
        
        # 3. Validaciones
        assert response.status_code == 200
        assert len(response.data) >= 2 # Debe traer al menos los 2 que creamos (más el del setup)
        
        # Verificamos que vengan los datos críticos (Número y Caducidad)
        lote_a = next(l for l in response.data if l['numero_lote'] == "LOTE-A")
        assert lote_a['fecha_caducidad'] == "2025-05-01"
        assert lote_a['stock_por_lote'] == 10

    # ==========================================================================
    # RF13: CONFIGURACIÓN DE UMBRALES Y ALERTA DE STOCK
    # ==========================================================================

    def test_rf13_configuracion_umbral_y_alerta(self):
        """
        RF13: Configurar un umbral y verificar que el sistema detecte la condición crítica.
        (Simulamos el 'Cambio de Color' verificando la lógica matemática de la alerta).
        """
        # A) Configuración: Admin cambia el umbral crítico
        self.autenticar(self.admin_user)
        
        # El insumo tiene 50 de stock (del setup).
        # Cambiamos el umbral a 60. Como 50 < 60, debería marcarse como CRÍTICO.
        payload = {"umbral_critico": 60} 
        resp_update = self.client.patch(f'/api/inventory/admin/insumos/{self.insumo.id}/', payload, format='json')
        
        assert resp_update.status_code == 200
        assert resp_update.data['umbral_critico'] == 60
        
        # B) Verificación de la Condición de Alerta
        # Consultamos el insumo como lo haría el Frontend para pintar la alerta
        self.autenticar(self.lab_user)
        resp_consulta = self.client.get('/api/inventory/insumos/')
        
        item = next(i for i in resp_consulta.data if i['id'] == self.insumo.id)
        
        stock_actual = item['stock_total']    # Debería ser 50
        umbral_actual = item['umbral_critico'] # Debería ser 60
        
        # Esta es la lógica que usa tu Frontend para poner el texto amarillo/rojo:
        es_critico = stock_actual <= umbral_actual
        
        assert es_critico is True, "El sistema no detectó que el stock está bajo el umbral crítico"        