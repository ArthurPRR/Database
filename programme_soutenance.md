# programme soutenance

## Vérifier le cluster

```bash
kubectl cluster-info
kubectl get nodes
kubectl get pods -n jsonl-db
kubectl get pvc -n jsonl-db
kubectl get services -n jsonl-db
```

## API principale

```bash
kubectl port-forward -n jsonl-db service/database-primary 8000:8000
```

puis ouvrir `http://localhost:8000/docs`.

dans un autre terminal :

```bash
kubectl port-forward -n jsonl-db service/database-replicas 8001:8000
```



## CRUD

### 1. Créer
```bash
curl -X POST http://localhost:8000/documents \
  -H 'Content-Type: application/json' \
  -d '{"id":42,"name":"Alice"}'
```

### 2. Lire
```bash
curl http://localhost:8000/documents/42
```

### 3. Modifier
```bash
curl -X PATCH http://localhost:8000/documents/42 \
  -H 'Content-Type: application/json' \
  -d '{"name":"Bob"}'
```

### 4. Vérifier la modification
```bash
curl http://localhost:8000/documents/42
```

### 5. Supprimer
```bash
curl -X DELETE http://localhost:8000/documents/42
```

### 6. Vérifier la suppression
```bash
curl -i http://localhost:8000/documents/42
```


## Persistance des données
```bash
kubectl get pods -n jsonl-db
kubectl delete pod NOM_DU_POD -n jsonl-db
kubectl get pods -n jsonl-db -w
```