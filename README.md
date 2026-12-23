# LANDERAI-BE
LANDERAI-BE
## Revision Worker 배포

기존 5개 Lambda는 공통 ZIP 패키지를 사용합니다. Revision Worker는 ARM64
컨테이너 이미지로 배포합니다. 로컬에서 Revision Worker를 실행할 때는
다음 의존성을 설치합니다.

```sh
pip install -r requirements-revision-worker.txt
python -m playwright install chromium
```

최초 전환은 환경별(dev, prod)로 진행합니다.

1. LANDERAI-INFRA의 해당 환경 디렉터리에서 ECR 저장소와 GitHub Actions
   배포 권한을 먼저 생성합니다.

   ```sh
   terraform apply -target=aws_ecr_repository_policy.revision_worker -target=aws_iam_role_policy_attachment.github_actions_lambda_deploy
   ```

2. Backend CI/CD 워크플로를 해당 브랜치(dev는 develop, prod는 main)에서
   수동 실행하고 `bootstrap_revision_worker`를 활성화합니다. 이 실행은
   이미지를 ECR의 `bootstrap` 태그로 올립니다.
3. Terraform plan으로 Revision Worker 교체 및 SQS 이벤트 소스 매핑 교체를
   확인한 후 전환합니다. 기존 작업이 처리되는 시간과 교체 중 요청 지연을
   고려하여 실행 시간을 정합니다.

   ```sh
   terraform plan -replace=aws_lambda_event_source_mapping.revision_worker -out=revision-worker.tfplan
   terraform apply revision-worker.tfplan
   ```

이후 develop/main push에서 GitHub Actions가 커밋 SHA 태그의 이미지를 ECR에
올리고 `aws lambda update-function-code --image-uri`로 Worker를 업데이트합니다.
Terraform은 CI/CD가 관리하는 코드 이미지 변경을 무시합니다.
