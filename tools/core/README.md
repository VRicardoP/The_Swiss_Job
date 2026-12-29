# tools/core — herramientas de DESARROLLO del núcleo

`dev_eval.py` mide el nDCG del corpus de desarrollo y sella el universo evaluado:
es el instrumento de medida del gate de matching. No corre en producción ni viaja
en la imagen del núcleo (DT-148 B5):

```bash
python tools/core/dev_eval.py …
```

**Importa `jobhunt_core`**, que está instalado en el contenedor: las herramientas
dependen del núcleo y el núcleo no sabe que existen.

Su test vive en `jobhunt_core/tests/test_integration_dev_eval.py`, porque otros
tests del núcleo usan sus helpers; la costura es `jobhunt_core/tests/dev_tools.py`.

El entrenador del cross-encoder se retiró con esa política (DT-151 R-15).
