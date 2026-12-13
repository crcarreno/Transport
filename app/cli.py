import click
from flask import current_app
from flask.cli import with_appcontext

from app.extensions import db
from app.models import Camion, Categoria, Chofer, Empresa, Parametro, Usuario


CATEGORIAS = [
    ("B9", "B9"),
    ("B18", "B18"),
    ("B27", "B27"),
    ("B36", "B36"),
    ("B45", "B45"),
    ("B54", "B54"),
    ("B63", "B63"),
    ("B72", "B72"),
    ("C74", "C74"),
    ("P30", "P30"),
    ("P45", "P45"),
    ("P60", "P60"),
]


@click.command("seed-admin")
@click.option("--username", default=None, help="Usuario administrador.")
@click.option("--password", default=None, help="Contraseña del administrador.")
@with_appcontext
def seed_admin(username, password):
    username = username or click.prompt(
        "Usuario administrador",
        default=current_app.config["ADMIN_USERNAME"],
        show_default=True,
    )
    password = password or click.prompt(
        "Contraseña",
        default=current_app.config["ADMIN_PASSWORD"],
        hide_input=True,
        show_default=False,
        confirmation_prompt=False,
    )

    usuario = Usuario.query.filter_by(username=username).first()
    if usuario is None:
        usuario = Usuario(username=username, nombre="Administrador", rol="admin")
        usuario.set_password(password)
        db.session.add(usuario)
        click.echo(f"Usuario '{username}' creado.")
    else:
        usuario.set_password(password)
        usuario.nombre = usuario.nombre or "Administrador"
        usuario.rol = "admin"
        usuario.activo = True
        click.echo(f"Usuario '{username}' actualizado.")
    db.session.commit()


@click.command("seed-catalogos")
@with_appcontext
def seed_catalogos():
    for nombre in ("Grupasa", "LaarCourier"):
        empresa = Empresa.query.filter_by(nombre=nombre).first()
        if empresa is None:
            db.session.add(Empresa(nombre=nombre, tipo="cliente", activo=True))
    db.session.flush()

    grupasa = Empresa.query.filter_by(nombre="Grupasa").first()
    laar = Empresa.query.filter_by(nombre="LaarCourier").first()

    def _seed_categorias(empresa, codigos):
        if empresa is None:
            return
        for codigo, descripcion in codigos:
            exists = Categoria.query.filter_by(
                empresa_id=empresa.id, codigo=codigo
            ).first()
            if exists is None:
                db.session.add(
                    Categoria(
                        empresa_id=empresa.id,
                        codigo=codigo,
                        descripcion=descripcion,
                        activo=True,
                    )
                )

    _seed_categorias(grupasa, CATEGORIAS)
    _seed_categorias(laar, [("B18", "B18")])

    parametros = (
        ("precio_diesel", "3.20", "Precio de referencia del diésel por galón."),
        ("rendimiento_km_gal", "10", "Rendimiento de referencia (km por galón)."),
    )
    for clave, valor, descripcion in parametros:
        if Parametro.query.filter_by(clave=clave).first() is None:
            db.session.add(
                Parametro(clave=clave, valor=valor, descripcion=descripcion)
            )

    if Camion.query.count() == 0:
        db.session.add(
            Camion(
                placa="SIN-PLACA",
                marca="Genérico",
                modelo="Camión de ejemplo",
                rendimiento_km_gal=10,
                activo=True,
            )
        )

    if Chofer.query.count() == 0:
        db.session.add(
            Chofer(
                nombre="Chofer de ejemplo",
                pct_conductor=21,
                activo=True,
            )
        )

    db.session.commit()
    click.echo("Catálogos iniciales asegurados (categorías, empresas, camión y chofer).")


def register_cli(app):
    app.cli.add_command(seed_admin)
    app.cli.add_command(seed_catalogos)
