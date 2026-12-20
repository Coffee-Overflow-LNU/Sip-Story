from diagrams import Cluster, Diagram, Edge
from diagrams.aws.compute import EC2Instances, EKS, ECR
from diagrams.aws.database import RDS, ElastiCache
from diagrams.aws.general import InternetAlt1, Users
from diagrams.aws.integration import MQ
from diagrams.aws.management import AmazonManagedGrafana, AmazonManagedPrometheus, CloudwatchLogs
from diagrams.aws.network import CloudFront, ELB, Endpoint, NATGateway, Route53
from diagrams.aws.security import CertificateManager, IAMRole, KMS, SecretsManager, WAF
from diagrams.aws.storage import S3
from diagrams.onprem.ci import GithubActions
from diagrams.onprem.database import ClickHouse

GRAPH = {"fontsize": "22", "fontname": "DejaVu Sans", "pad": "0.4", "nodesep": "0.45", "ranksep": "0.9", "splines": "spline"}
NODE = {"fontname": "DejaVu Sans", "fontsize": "12"}
dashed = {"style": "dashed", "color": "gray40"}

with Diagram("Sip-Story: розгортання в AWS (eu-central-1)", filename="sip-story_aws", show=False,
             direction="TB", graph_attr=GRAPH, node_attr=NODE, outformat="png"):
    users = Users("Користувачі")
    github = GithubActions("GitHub Actions\nCI/CD")

    with Cluster("Зовнішні сервіси"):
        external = InternetAlt1("Google Books, Open Library,\nAI-модель, Google OAuth")

    with Cluster("Глобальний периметр AWS"):
        dns = Route53("Route 53")
        cdn = CloudFront("CloudFront\n/, /api/*, /files/*")
        waf = WAF("AWS WAF\n(web ACL на CloudFront)")
        acm = CertificateManager("ACM\nсертифікати")
        spa = S3("S3: SPA\n(OAC)")
        files = S3("S3: EPUB, обкладинки\nversioning, SSE-KMS")

    with Cluster("VPC 10.0.0.0/16, eu-central-1"):
        alb = ELB("ALB\nпублічні підмережі a, b\nлише з CloudFront")
        eks = EKS("EKS control plane")
        with Cluster("VPC endpoints"):
            vpce_s3 = Endpoint("S3 (gateway)")
            vpce_if = Endpoint("ECR, Secrets Manager,\nSTS, Logs (interface)")

        with Cluster("AZ eu-central-1a"):
            nat_a = NATGateway("NAT a")
            nodes_a = EC2Instances("EKS вузли a\n2 × t3.large\nGateway, 7 сервісів, воркери")
            rds_a = RDS("RDS PostgreSQL\nprimary")
            redis_a = ElastiCache("Redis primary")
            mq_a = MQ("RabbitMQ\n2 вузли кластера")

        with Cluster("AZ eu-central-1b"):
            nat_b = NATGateway("NAT b")
            nodes_b = EC2Instances("EKS вузли b\n2 × t3.large\nGateway, 7 сервісів, воркери")
            ch = ClickHouse("ClickHouse\nвузол t3.large + EBS")
            rds_b = RDS("RDS PostgreSQL\nstandby")
            redis_b = ElastiCache("Redis replica")
            mq_b = MQ("RabbitMQ\n1 вузол кластера")

    with Cluster("Регіональні сервіси AWS"):
        ecr = ECR("ECR\nобрази")
        secrets = SecretsManager("Secrets Manager")
        kms = KMS("KMS")
        oidc = IAMRole("IAM роль деплою\n(GitHub OIDC)")
        amp = AmazonManagedPrometheus("Managed\nPrometheus")
        grafana = AmazonManagedGrafana("Managed\nGrafana")
        logs = CloudwatchLogs("CloudWatch Logs")

    users >> Edge(label="DNS", **dashed) >> dns
    users >> Edge(label="HTTPS") >> cdn
    waf >> Edge(label="фільтрує", **dashed) >> cdn
    acm >> Edge(**dashed) >> cdn
    acm >> Edge(**dashed) >> alb
    cdn >> Edge(label="/") >> spa
    cdn >> Edge(label="/files, signed cookie") >> files
    cdn >> Edge(label="/api/*") >> alb

    alb >> [nodes_a, nodes_b]
    eks >> Edge(**dashed) >> [nodes_a, nodes_b]

    [nodes_a, nodes_b] >> rds_a
    rds_a >> Edge(label="синхронна реплікація", style="dashed") >> rds_b
    [nodes_a, nodes_b] >> redis_a
    redis_a >> Edge(style="dashed") >> redis_b
    [nodes_a, nodes_b] >> mq_a
    mq_a >> Edge(label="quorum queues", style="dashed") >> mq_b
    [nodes_a, nodes_b] >> ch

    nodes_a >> nat_a >> external
    nodes_b >> nat_b >> external
    [nodes_a, nodes_b] >> vpce_s3 >> files
    [nodes_a, nodes_b] >> vpce_if
    vpce_if >> Edge(**dashed) >> [ecr, secrets, logs]
    secrets >> Edge(**dashed) >> kms

    [nodes_a, nodes_b] >> Edge(label="метрики", **dashed) >> amp >> grafana

    github >> Edge(label="OIDC") >> oidc
    oidc >> ecr
    oidc >> Edge(label="helm upgrade") >> eks
